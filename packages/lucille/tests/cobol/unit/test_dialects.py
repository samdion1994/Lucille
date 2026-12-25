"""Unit tests for COBOL dialect specifications, lexer/parser integration, and CLI/config wiring."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from lucille.cobol.cli._common import _DIALECT_MAP, _add_dialect_arg
from lucille.cobol.config.project import ConfigError, build_config
from lucille.cobol.dialects import (
    AnsiCobolDialect,
    CobolDialect,
    DialectDiagnostic,
    GnuCobolDialect,
    IBMEnterpriseCobol,
    IBMEnterpriseDialect,
    MicroFocusDialect,
    get_dialect,
)
from lucille.cobol.lexer import CobolLexer, TokenType
from lucille.cobol.parser import CobolParser, parse_cobol
from lucille.cobol.plugins.options import DialectType, ErrorRecoveryMode


class TestDialectRegistry:
    """Test dialect registration, lookup, and base specification behavior."""

    @pytest.mark.parametrize(
        ("dialect_key", "expected_cls", "expected_enum"),
        [
            (
                DialectType.IBM_ENTERPRISE,
                IBMEnterpriseDialect,
                DialectType.IBM_ENTERPRISE,
            ),
            (DialectType.ANSI_COBOL, AnsiCobolDialect, DialectType.ANSI_COBOL),
            (DialectType.MICRO_FOCUS, MicroFocusDialect, DialectType.MICRO_FOCUS),
            (DialectType.GNU_COBOL, GnuCobolDialect, DialectType.GNU_COBOL),
            ("ibm-enterprise", IBMEnterpriseDialect, DialectType.IBM_ENTERPRISE),
            ("ibm_enterprise", IBMEnterpriseDialect, DialectType.IBM_ENTERPRISE),
            ("ansi-cobol", AnsiCobolDialect, DialectType.ANSI_COBOL),
            ("ansi_cobol", AnsiCobolDialect, DialectType.ANSI_COBOL),
            ("micro-focus", MicroFocusDialect, DialectType.MICRO_FOCUS),
            ("micro_focus", MicroFocusDialect, DialectType.MICRO_FOCUS),
            ("gnu-cobol", GnuCobolDialect, DialectType.GNU_COBOL),
            ("gnu_cobol", GnuCobolDialect, DialectType.GNU_COBOL),
        ],
    )
    def test_get_dialect_lookup(
        self,
        dialect_key: DialectType | str,
        expected_cls: type[CobolDialect],
        expected_enum: DialectType,
    ) -> None:
        spec = get_dialect(dialect_key)
        assert isinstance(spec, expected_cls)
        assert spec.dialect_type is expected_enum

    def test_get_dialect_unknown_string_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown COBOL dialect"):
            get_dialect("cobol-68")

    def test_get_dialect_invalid_type_raises(self) -> None:
        with pytest.raises(TypeError, match="DialectType or str"):
            get_dialect(123)  # type: ignore[arg-type]

    def test_diagnostic_to_dict(self) -> None:
        diag = DialectDiagnostic(
            code="ANSI-COMP-3",
            message="COMP-3 not allowed",
            severity="error",
            line=10,
            column=12,
            construct="COMP-3",
        )
        assert diag.to_dict() == {
            "code": "ANSI-COMP-3",
            "message": "COMP-3 not allowed",
            "severity": "error",
            "line": 10,
            "column": 12,
            "construct": "COMP-3",
        }

    def test_base_dialect_normalizes_extra_reserved_words(self) -> None:
        custom = CobolDialect(
            dialect_type=DialectType.IBM_ENTERPRISE,
            name="Custom",
            extra_reserved_words={"comp-x": "COMP_5"},
        )
        assert custom.extra_reserved_words["COMP-X"] == "COMP_5"
        with pytest.raises(TypeError):
            custom.extra_reserved_words["NEW"] = "COMP"  # type: ignore[index]


class TestIBMEnterpriseDialect:
    """Ensure IBM_ENTERPRISE preserves 100% existing behavior."""

    def test_ibm_enterprise_lexer_shares_class_keywords(self) -> None:
        lexer = CobolLexer(
            "01 WS-A PIC X.", dialect=DialectType.IBM_ENTERPRISE, free_form=True
        )
        assert lexer._keywords is CobolLexer.KEYWORDS

    def test_ibm_enterprise_allows_all_ibm_constructs_without_dialect_errors(
        self,
    ) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. IBMPROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PACKED PIC S9(5) COMP-3.
       01 WS-NATIVE PIC S9(4) COMP-5.
       01 WS-DBCS   PIC G(4) DISPLAY-1.
       01 WS-OUT    PIC X(16).
       PROCEDURE DIVISION.
           EXEC SQL SELECT 1 INTO :WS-PACKED FROM SYSIBM.SYSDUMMY1 END-EXEC.
           EXEC CICS RETURN END-EXEC.
           EXEC DLI GU SEGMENT(CUST) END-EXEC.
           MOVE FUNCTION BIT-OF(WS-OUT) TO WS-OUT.
           GOBACK.
"""
        result = parse_cobol(source, dialect=DialectType.IBM_ENTERPRISE)
        assert result.success
        assert result.errors == []
        assert result.ast is not None
        assert get_dialect(DialectType.IBM_ENTERPRISE).validate_ast(result.ast) == []

    def test_ibm_enterprise_tables_preserved(self) -> None:
        spec = get_dialect(DialectType.IBM_ENTERPRISE)
        assert spec.intrinsic_functions == frozenset(
            IBMEnterpriseCobol.IBM_INTRINSIC_FUNCTIONS
        )
        assert spec.is_intrinsic_function("bit-of")
        assert spec.is_intrinsic_function("CURRENT-DATE")
        assert not spec.allows_dollar_set
        assert spec.allows_free_directives


class TestAnsiCobolDialect:
    """Test strict ANSI COBOL-85/2002 validation and keyword adjustments."""

    def test_valid_ansi_program_passes_cleanly(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. ANSIPRG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-AMT  PIC S9(5)V99 PACKED-DECIMAL.
       01 WS-CNT  PIC S9(4) BINARY.
       01 WS-NAME PIC X(20).
       01 WS-DATE PIC X(21).
       PROCEDURE DIVISION.
           MOVE FUNCTION CURRENT-DATE TO WS-DATE.
           MOVE FUNCTION UPPER-CASE(WS-NAME) TO WS-NAME.
           STOP RUN.
"""
        result = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert result.success
        assert result.errors == []
        assert result.warnings == []

    def test_ansi_flags_exec_cics_sql_dli(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BADEXEC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       EXEC SQL INCLUDE SQLCA END-EXEC.
       01 WS-X PIC X(10).
       PROCEDURE DIVISION.
           EXEC CICS RETURN END-EXEC.
           EXEC SQL SELECT 1 INTO :WS-X FROM DUAL END-EXEC.
           EXEC DLI GU SEGMENT(EMP) END-EXEC.
           STOP RUN.
"""
        result = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert not result.success
        assert result.ast is not None
        diagnostics = get_dialect(DialectType.ANSI_COBOL).validate_ast(result.ast)
        codes = [d.code for d in diagnostics]
        assert "ANSI-EXEC-CICS" in codes
        assert codes.count("ANSI-EXEC-SQL") == 2  # DATA + PROCEDURE
        assert "ANSI-EXEC-DLI" in codes

    def test_ansi_flags_ibm_usages_and_screen_section(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BADDATA.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-PACK PIC S9(5) COMP-3.
       01 WS-NAT  PIC S9(4) COMP-5.
       01 WS-DBCS PIC G(4) DISPLAY-1.
       SCREEN SECTION.
       01 SCR-MAIN.
          05 LINE 1 COL 1 VALUE "HELLO".
       PROCEDURE DIVISION.
           STOP RUN.
"""
        result = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert not result.success
        assert result.ast is not None
        diagnostics = get_dialect(DialectType.ANSI_COBOL).validate_ast(result.ast)
        codes = {d.code for d in diagnostics}
        assert "ANSI-COMP-3" in codes
        assert "ANSI-COMP-5" in codes
        assert "ANSI-DISPLAY-1" in codes
        assert "ANSI-SCREEN-SECTION" in codes

    def test_ansi_flags_ibm_only_intrinsics_but_allows_standard_and_literals(
        self,
    ) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BADFUNC.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(16).
       01 WS-B PIC X(32).
       PROCEDURE DIVISION.
           MOVE FUNCTION BIT-OF(WS-A) TO WS-B.
           MOVE FUNCTION HEX-OF(WS-A) TO WS-B.
           MOVE FUNCTION UUID4 TO WS-B.
           MOVE FUNCTION CURRENT-DATE TO WS-B.
           DISPLAY "FUNCTION BIT-OF(WS-A)".
           STOP RUN.
"""
        result = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert not result.success
        assert result.ast is not None
        diagnostics = get_dialect(DialectType.ANSI_COBOL).validate_ast(result.ast)
        constructs = {d.construct for d in diagnostics}
        assert constructs == {"FUNCTION BIT-OF", "FUNCTION HEX-OF", "FUNCTION UUID4"}
        assert all(d.code == "ANSI-IBM-INTRINSIC" for d in diagnostics)

    def test_ansi_flags_nonstandard_vendor_intrinsic_with_parens(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. VENDORFN.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC X(20).
       PROCEDURE DIVISION.
           MOVE FUNCTION SUBSTITUTE(WS-A, "A", "B") TO WS-A.
           STOP RUN.
"""
        result = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert not result.success
        assert result.ast is not None
        diagnostics = get_dialect(DialectType.ANSI_COBOL).validate_ast(result.ast)
        assert [d.code for d in diagnostics] == ["ANSI-NONSTANDARD-INTRINSIC"]
        assert diagnostics[0].construct == "FUNCTION SUBSTITUTE"

    def test_ansi_error_recovery_fail_fast_vs_collect_all(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MULTIERR.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A PIC S9(5) COMP-3.
       01 WS-B PIC S9(4) COMP-5.
       PROCEDURE DIVISION.
           EXEC CICS RETURN END-EXEC.
           STOP RUN.
"""
        fail_fast = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.FAIL_FAST,
        )
        collect_all = parse_cobol(
            source,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
        )
        assert not fail_fast.success
        assert len(fail_fast.errors) == 1
        assert not collect_all.success
        assert len(collect_all.errors) == 3

    def test_ansi_flags_free_directives_and_resets_on_parser_reuse(self) -> None:
        bad_source = """\
>>DEFINE FLAG AS 1
IDENTIFICATION DIVISION.
PROGRAM-ID. DIRBAD.
PROCEDURE DIVISION.
>>IF FLAG = 1
    DISPLAY "ON".
>>END-IF
    STOP RUN.
"""
        clean_source = """\
IDENTIFICATION DIVISION.
PROGRAM-ID. CLEAN.
PROCEDURE DIVISION.
    STOP RUN.
"""
        parser = CobolParser(
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            free_form=True,
        )
        res1 = parser.parse(bad_source)
        assert not res1.success
        assert any("ANSI-FREE-DIRECTIVE" in str(e) for e in res1.errors)

        res2 = parser.parse(clean_source)
        assert res2.success
        assert res2.errors == []

    def test_ansi_unreserves_ibm_only_keywords_in_lexer(self) -> None:
        ibm_tokens = CobolLexer(
            "01 SERVICE PIC X.", dialect=DialectType.IBM_ENTERPRISE, free_form=True
        ).tokenize()
        ansi_tokens = CobolLexer(
            "01 SERVICE PIC X.", dialect=DialectType.ANSI_COBOL, free_form=True
        ).tokenize()
        ibm_service = next(t for t in ibm_tokens if t.value.upper() == "SERVICE")
        ansi_service = next(t for t in ansi_tokens if t.value.upper() == "SERVICE")
        assert ibm_service.type == TokenType.SERVICE
        assert ansi_service.type == TokenType.IDENTIFIER


class TestGnuCobolDialect:
    """Test GnuCOBOL reserved types, SCREEN SECTION, >> directives, and intrinsics."""

    def test_gnu_cobol_lexer_extra_reserved_types(self) -> None:
        src = "01 A BINARY-CHAR. 01 B BINARY-SHORT. 01 C BINARY-LONG. 01 D BINARY-DOUBLE. 01 E COMP-X."
        tokens = CobolLexer(
            src, dialect=DialectType.GNU_COBOL, free_form=True
        ).tokenize()
        by_val = {t.value.upper(): t.type for t in tokens if t.value}
        assert by_val["BINARY-CHAR"] == TokenType.COMP
        assert by_val["BINARY-SHORT"] == TokenType.COMP
        assert by_val["BINARY-LONG"] == TokenType.COMP
        assert by_val["BINARY-DOUBLE"] == TokenType.COMP
        assert by_val["COMP-X"] == TokenType.COMP_5

        # IBM_ENTERPRISE keeps them as IDENTIFIER (zero behavior change)
        ibm_tokens = CobolLexer(
            src, dialect=DialectType.IBM_ENTERPRISE, free_form=True
        ).tokenize()
        ibm_by_val = {t.value.upper(): t.type for t in ibm_tokens if t.value}
        assert ibm_by_val["BINARY-LONG"] == TokenType.IDENTIFIER
        assert ibm_by_val["COMP-X"] == TokenType.IDENTIFIER

    def test_gnu_cobol_parses_types_directives_screen_and_intrinsics(self) -> None:
        source = """\
>>SOURCE FORMAT IS FREE
>>DEFINE USE-FAST AS 1
IDENTIFICATION DIVISION.
PROGRAM-ID. GNUPROG.
DATA DIVISION.
WORKING-STORAGE SECTION.
01 WS-CHAR   BINARY-CHAR SIGNED.
01 WS-SHORT  BINARY-SHORT UNSIGNED.
01 WS-LONG   USAGE BINARY-LONG UNSIGNED.
01 WS-DOUBLE BINARY-DOUBLE.
01 WS-CLONG  BINARY-C-LONG.
01 WS-COMPX  PIC X(4) COMP-X.
01 WS-TEXT   PIC X(40).
SCREEN SECTION.
01 MAIN-SCR.
   05 LINE 1 COL 1 VALUE "GNUCOBOL".
PROCEDURE DIVISION.
>>IF USE-FAST = 1
    MOVE FUNCTION CONCATENATE("A", "B") TO WS-TEXT.
    MOVE FUNCTION SUBSTITUTE(WS-TEXT, "A", "Z") TO WS-TEXT.
>>ELSE
    MOVE "SLOW" TO WS-TEXT.
>>END-IF
    STOP RUN.
"""
        result = parse_cobol(source, dialect=DialectType.GNU_COBOL)
        assert result.success
        assert result.errors == []
        assert result.ast is not None

        items = {item.name: item for item in result.ast.get_data_items()}
        assert items["WS-CHAR"].usage == "BINARY-CHAR"
        assert items["WS-CHAR"].usage_unsigned is False
        assert items["WS-SHORT"].usage == "BINARY-SHORT"
        assert items["WS-SHORT"].usage_unsigned is True
        assert items["WS-LONG"].usage == "BINARY-LONG"
        assert items["WS-LONG"].usage_unsigned is True
        assert items["WS-DOUBLE"].usage == "BINARY-DOUBLE"
        assert items["WS-CLONG"].usage == "BINARY-C-LONG"
        assert items["WS-COMPX"].usage == "COMP-X"

        # Active >>IF branch kept, >>ELSE branch blanked
        moves = [
            s for s in result.ast.get_all_statements() if s.statement_type == "MOVE"
        ]
        assert len(moves) == 2

        spec = get_dialect(DialectType.GNU_COBOL)
        assert spec.allows_screen_section is True
        assert spec.allows_free_directives is True
        assert spec.is_intrinsic_function("CONCATENATE")
        assert spec.is_intrinsic_function("SUBSTITUTE")
        assert spec.is_intrinsic_function("MODULE-ID")
        assert spec.is_intrinsic_function("STORED-CHAR-LENGTH")
        assert spec.validate_ast(result.ast) == []

    def test_gnu_cobol_warns_on_mainframe_cics_and_ims(self) -> None:
        source = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. GNUCICS.
       PROCEDURE DIVISION.
           EXEC CICS RETURN END-EXEC.
           EXEC DLI GU SEGMENT(CUST) END-EXEC.
           STOP RUN.
"""
        result = parse_cobol(source, dialect=DialectType.GNU_COBOL)
        assert result.success  # warnings only, not hard errors
        assert any("GNU-EXEC-CICS" in w for w in result.warnings)
        assert any("GNU-EXEC-IMS" in w for w in result.warnings)


class TestMicroFocusDialect:
    """Test Micro Focus extensions ($SET, COMP-5/COMP-X, SCREEN SECTION, >> directives)."""

    def test_micro_focus_dollar_set_free_and_constants(self) -> None:
        source = """\
      $SET SOURCEFORMAT"FREE"
      $SET CONSTANT FEATURE-X=1
IDENTIFICATION DIVISION.
PROGRAM-ID. MFPROG.
DATA DIVISION.
WORKING-STORAGE SECTION.
      $SET NOIBMCOMP
01 WS-NAT  PIC S9(4) COMP-5.
01 WS-HEX  PIC X(4) COMP-X.
01 WS-MSG  PIC X(20).
SCREEN SECTION.
01 MF-SCREEN.
   05 LINE 2 COL 5 VALUE "MICRO FOCUS".
PROCEDURE DIVISION.
>>IF FEATURE-X = 1
    MOVE "ENABLED" TO WS-MSG.
>>ELSE
    MOVE "DISABLED" TO WS-MSG.
>>END-IF
    STOP RUN.
"""
        result = parse_cobol(source, dialect=DialectType.MICRO_FOCUS)
        assert result.success
        assert result.errors == []
        assert result.ast is not None

        items = {item.name: item for item in result.ast.get_data_items()}
        assert items["WS-NAT"].usage == "COMP-5"
        assert items["WS-HEX"].usage == "COMP-X"
        # Verify line numbers preserved across blanked $SET directives
        assert items["WS-NAT"].location.line == 8

        moves = [
            s for s in result.ast.get_all_statements() if s.statement_type == "MOVE"
        ]
        assert len(moves) == 1
        assert "ENABLED" in str(moves[0].to_dict())

        spec = get_dialect(DialectType.MICRO_FOCUS)
        assert spec.allows_screen_section is True
        assert spec.allows_dollar_set is True
        assert spec.allows_free_directives is True
        assert spec.validate_ast(result.ast) == []

    def test_micro_focus_fixed_format_dollar_set(self) -> None:
        source = """\
000100$SET DIALECT"MF"
000200 IDENTIFICATION DIVISION.
000300 PROGRAM-ID. MFFIXED.
000400 DATA DIVISION.
000500 WORKING-STORAGE SECTION.
000600 01 WS-X PIC X(4) COMP-X.
000700 PROCEDURE DIVISION.
000800     STOP RUN.
"""
        result = parse_cobol(source, dialect=DialectType.MICRO_FOCUS)
        assert result.success
        assert result.ast is not None
        assert result.ast.program_name == "MFFIXED"
        items = {item.name: item for item in result.ast.get_data_items()}
        assert items["WS-X"].usage == "COMP-X"
        assert items["WS-X"].location.line == 6


class TestCliAndProjectConfigDialects:
    """Verify CLI --dialect choices and lucille.toml project.dialect accept all dialects."""

    @pytest.mark.parametrize(
        ("cli_name", "expected_enum"),
        [
            ("ibm-enterprise", DialectType.IBM_ENTERPRISE),
            ("ansi-cobol", DialectType.ANSI_COBOL),
            ("micro-focus", DialectType.MICRO_FOCUS),
            ("gnu-cobol", DialectType.GNU_COBOL),
        ],
    )
    def test_cli_dialect_arg_and_map(
        self, cli_name: str, expected_enum: DialectType
    ) -> None:
        parser = argparse.ArgumentParser()
        _add_dialect_arg(parser)
        args = parser.parse_args(["--dialect", cli_name])
        assert args.dialect == cli_name
        assert _DIALECT_MAP[args.dialect] is expected_enum

    @pytest.mark.parametrize(
        "dialect_name",
        ["ibm-enterprise", "ansi-cobol", "micro-focus", "gnu-cobol"],
    )
    def test_project_config_accepts_all_dialects(self, dialect_name: str) -> None:
        cfg = build_config({"project": {"dialect": dialect_name}}, Path("lucille.toml"))
        assert cfg.dialect == dialect_name

    def test_project_config_rejects_unknown_dialect(self) -> None:
        with pytest.raises(ConfigError, match="dialect"):
            build_config({"project": {"dialect": "acucobol"}}, Path("lucille.toml"))


class TestDialectExpansionAndEdgeRegressions:
    """Regressions for pre-expansion dialects, col-7 directives, and unreserved words."""

    def test_ansi_with_expansion_flags_free_directives(self, tmp_path: Path) -> None:
        from lucille.cobol.parser import parse_cobol_with_expansion

        source = """\
>>DEFINE FLAG AS 1
IDENTIFICATION DIVISION.
PROGRAM-ID. ANSICPY.
PROCEDURE DIVISION.
>>IF FLAG = 1
    DISPLAY "ON".
>>END-IF
    STOP RUN.
"""
        res = parse_cobol_with_expansion(
            source,
            filename="ansicpy.cbl",
            copybook_paths=[str(tmp_path)],
            process_conditionals=True,
            dialect=DialectType.ANSI_COBOL,
            free_form=True,
            preprocess_fixed=False,
        )
        assert not res.success
        assert any("ANSI-FREE-DIRECTIVE" in str(e) for e in res.errors)

    @pytest.mark.parametrize(
        "dialect", [DialectType.MICRO_FOCUS, DialectType.GNU_COBOL]
    )
    def test_dollar_set_constant_and_free_format_drive_copybook_expansion(
        self, tmp_path: Path, dialect: DialectType
    ) -> None:
        from lucille.cobol.parser import parse_cobol_with_expansion

        (tmp_path / "EXTRA.cpy").write_text(
            "01 WS-EXTRA PIC X(10).\n", encoding="utf-8"
        )
        source = """\
$SET SOURCEFORMAT"FREE"
$SET CONSTANT WANTEXTRA=1
IDENTIFICATION DIVISION.
PROGRAM-ID. MFCPY.
DATA DIVISION.
WORKING-STORAGE SECTION.
>>IF WANTEXTRA = 1
COPY EXTRA.
>>END-IF
PROCEDURE DIVISION.
    STOP RUN.
"""
        res = parse_cobol_with_expansion(
            source,
            filename="mfcpy.cbl",
            copybook_paths=[str(tmp_path)],
            process_conditionals=True,
            dialect=dialect,
        )
        assert res.success, res.errors
        assert res.ast is not None
        names = {item.name.upper() for item in res.ast.get_data_items()}
        assert "WS-EXTRA" in names

    def test_free_directives_with_star_or_slash_at_col_7_not_skipped(self) -> None:
        # >>IF A*B and >>IF A/B have '*' / '/' at index 6 (column 7)
        ansi_src = """\
>>IF A*B
>>IF A/B
      *>>IF COMMENTED
IDENTIFICATION DIVISION.
PROGRAM-ID. COL7.
PROCEDURE DIVISION.
    STOP RUN.
"""
        res = parse_cobol(
            ansi_src,
            dialect=DialectType.ANSI_COBOL,
            error_recovery=ErrorRecoveryMode.COLLECT_ALL,
            free_form=True,
            preprocess_fixed=False,
        )
        ansi_dir_errs = [e for e in res.errors if "ANSI-FREE-DIRECTIVE" in str(e)]
        assert len(ansi_dir_errs) == 2

        mf_src = """\
$SET A*B SOURCEFORMAT"FREE"
IDENTIFICATION DIVISION.
PROGRAM-ID. MFCOL7.
PROCEDURE DIVISION.
    DISPLAY "OK".
    STOP RUN.
"""
        mf_res = parse_cobol(mf_src, dialect=DialectType.MICRO_FOCUS)
        assert mf_res.success, mf_res.errors
        assert mf_res.ast is not None
        assert mf_res.ast.program_name == "MFCOL7"

    def test_ansi_unreserved_eject_in_move_and_lexer_is_reserved_word(self) -> None:
        from lucille.cobol.lexer import Token
        from lucille.cobol.models.walk import own_statements

        src = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. EJECTOK.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 EJECT PIC X OCCURS 3.
       PROCEDURE DIVISION.
           MOVE "A" TO EJECT(1).
           STOP RUN.
"""
        res = parse_cobol(src, dialect=DialectType.ANSI_COBOL)
        assert res.success, res.errors
        assert res.ast is not None
        stmt_types = [type(s).__name__ for s in own_statements(res.ast)]
        assert stmt_types == ["MoveStatement", "StopStatement"]

        # _is_reserved_word consults instance self._keywords, not cls.KEYWORDS
        gnu_lex = CobolLexer("", dialect=DialectType.GNU_COBOL, free_form=True)
        ansi_lex = CobolLexer("", dialect=DialectType.ANSI_COBOL, free_form=True)
        assert gnu_lex._is_reserved_word(Token(TokenType.COMP, "BINARY-LONG", 1, 1))
        assert not ansi_lex._is_reserved_word(Token(TokenType.EJECT, "EJECT", 1, 1))
