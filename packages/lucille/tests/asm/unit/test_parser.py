"""Tests for HlasmParser parse result shape."""

from lucille.asm.parser import HlasmParser, parse_hlasm
from lucille.asm.plugins.options import ErrorRecoveryMode
from lucille.asm.plugins.result import ParseResult

SIMPLE_HLASM = """\
MYRTN    CSECT
         USING *,R12
         ST    R14,SAVEAREA
         L     R15,=A(MYSUB)
         BALR  R14,R15
         L     R14,SAVEAREA
         BR    R14
SAVEAREA DS    F
         END   MYRTN
"""


class TestHlasmParser:
    def test_parse_returns_result(self):
        result = parse_hlasm(SIMPLE_HLASM, filename="TEST.ASM")
        assert isinstance(result, ParseResult)

    def test_successful_parse(self):
        result = parse_hlasm(SIMPLE_HLASM)
        assert result.success is True

    def test_ast_is_program(self):
        from lucille.asm.models.program import HlasmProgram

        result = parse_hlasm(SIMPLE_HLASM)
        assert result.ast is not None
        assert isinstance(result.ast, HlasmProgram)

    def test_statistics_populated(self):
        result = parse_hlasm(SIMPLE_HLASM)
        assert result.statistics.lines_processed > 0
        assert result.statistics.tokens_processed > 0

    def test_filename_in_result(self):
        result = parse_hlasm(SIMPLE_HLASM, filename="MYRTN.ASM")
        assert result.source_filename == "MYRTN.ASM"

    def test_empty_source(self):
        result = parse_hlasm("")
        assert isinstance(result, ParseResult)

    def test_collect_all_mode(self):
        parser = HlasmParser(recovery_mode=ErrorRecoveryMode.COLLECT_ALL)
        result = parser.parse(SIMPLE_HLASM)
        assert isinstance(result, ParseResult)

    def test_csect_and_dsect_collected(self):
        source = (
            "MYPGM    CSECT\n"
            "         USING *,R12\n"
            "WORKAREA DSECT\n"
            "FIELD1   DS    CL8\n"
            "         END   MYPGM\n"
        )
        result = parse_hlasm(source)
        assert result.success
        assert "MYPGM" in result.ast.csects
        assert "WORKAREA" in result.ast.dsects

    def test_program_name_from_csect_label(self):
        result = parse_hlasm(SIMPLE_HLASM)
        assert result.ast.program_name == "MYRTN"

    def test_program_name_falls_back_to_filename(self):
        # No CSECT label present, so the filename stem is used as the program name.
        source = "         USING *,R12\n         END\n"
        result = parse_hlasm(source, filename="FALLBACK.ASM")
        assert result.ast.program_name == "FALLBACK"

    def test_program_name_unknown_without_filename(self):
        source = "         USING *,R12\n         END\n"
        result = parse_hlasm(source)
        assert result.ast.program_name == "UNKNOWN"

    def test_program_name_csect_without_label(self):
        # CSECT with no label on its line (preceded by another line) cannot
        # supply a program name, so the fallback is used.
        source = "         USING *,R12\n         CSECT\n         END\n"
        result = parse_hlasm(source, filename="NOLABEL.ASM")
        assert result.ast.program_name == "NOLABEL"

    def test_lowercase_section_names_upper_cased(self):
        # Issue #18: HLASM symbols are not case-sensitive, and dependency
        # targets are upper-cased, so section and program names must be too.
        source = "main     csect\n         call  suba\nwork     dsect\n         end\n"
        result = parse_hlasm(source)
        assert result.ast.program_name == "MAIN"
        assert result.ast.csects == ["MAIN"]
        assert result.ast.dsects == ["WORK"]
        assert [d.target for d in result.ast.get_dependencies()] == ["SUBA"]

    def test_lowercase_program_name_matches_caller_target(self):
        # A caller's CALL target and the callee's program name compare equal.
        callee = parse_hlasm("Main     CSECT\n         END\n").ast
        caller = parse_hlasm("CALLER   CSECT\n         call  main\n         END\n").ast
        assert caller.get_dependencies()[0].target == callee.program_name

    def test_unnamed_csect_uses_file_stem_not_path(self):
        # Issue #24: the backend passes a full path; the name is its stem.
        source = "         CSECT\n         CALL  FOO\n         END\n"
        result = parse_hlasm(source, filename="/tmp/x/NONAME.asm")
        assert result.ast.program_name == "NONAME"
        assert result.source_filename == "/tmp/x/NONAME.asm"

    def test_filename_fallback_windows_path_and_lowercase(self):
        source = "         CSECT\n         END\n"
        result = parse_hlasm(source, filename="C:\\src\\asm\\mypgm.hlasm")
        assert result.ast.program_name == "MYPGM"

    def test_filename_fallback_keeps_extensionless_and_dotfile_names(self):
        source = "         CSECT\n         END\n"
        assert parse_hlasm(source, filename="src/PGM1").ast.program_name == "PGM1"
        assert parse_hlasm(source, filename=".hidden").ast.program_name == ".HIDDEN"
        assert parse_hlasm(source, filename="a.b.asm").ast.program_name == "A.B"

    def test_filename_fallback_to_unknown_for_directory_path(self):
        source = "         CSECT\n         END\n"
        assert parse_hlasm(source, filename="src/asm/").ast.program_name == "UNKNOWN"

    def test_comment_only_lines_skipped(self):
        source = "MYPGM    CSECT\n* this is a comment line\n         END   MYPGM\n"
        result = parse_hlasm(source)
        assert result.success
        # No statement node is produced for the comment line.
        directives = result.ast.find_all_by_type("ASSEMBLER_DIRECTIVE")
        assert any(d.directive.upper() == "CSECT" for d in directives)

    def test_exec_produces_macro_statement(self):
        source = (
            "MYPGM    CSECT\n         EXEC  CICS SEND MAP('M')\n         END   MYPGM\n"
        )
        result = parse_hlasm(source)
        macros = result.ast.find_all_by_type("MACRO_STATEMENT")
        assert any(m.macro_name.upper() == "EXEC" for m in macros)

    def test_parse_failure_returns_unsuccessful_result(self):
        # Passing a non-string triggers the exception path in parse().
        result = HlasmParser().parse(None)  # type: ignore[arg-type]
        assert result.success is False
        assert result.ast is None
        assert len(result.errors) == 1
        assert result.statistics.error_count == 1
