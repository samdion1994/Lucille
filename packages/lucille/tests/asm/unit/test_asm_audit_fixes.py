"""Regression tests for confirmed HLASM bugs fixed in audit pass."""

from __future__ import annotations

from pathlib import Path

from lucille.asm import parse_hlasm
from lucille.asm.lexer import TokenType, tokenize_hlasm
from lucille.asm.macros.library import DirectoryMacroLibrary


def _card(body: str, cont: str = " ") -> str:
    """Build a 72-column HLASM source card with *cont* in column 72."""
    assert len(body) <= 71, f"body too long ({len(body)}): {body!r}"
    return body.ljust(71) + cont + "\n"


def _expand(src: str) -> list[tuple[str | None, str, str]]:
    """Expand macros in *src* and return generated ``(label, opcode, operands)``."""
    result = parse_hlasm(src)
    assert result.success, result.errors
    assert not result.warnings, f"unexpected warnings: {result.warnings}"
    assert result.ast is not None
    return [
        (s.label, s.opcode, s.operands)
        for s in result.ast.children
        if s.macro_origin is not None
    ]


# ---------------------------------------------------------------------------
# Bug 16: Keep operands_open on conditional-assembly trailing operators
# ---------------------------------------------------------------------------


def test_conditional_assembly_multiline_setc_and_seta_continuations() -> None:
    """SETC ending with '.' and SETA ending with '+' keep operands open across col-72."""
    src = (
        "         MACRO\n"
        "         BUILD\n"
        "         LCLC  &S\n"
        "         LCLA  &N\n"
        + _card("&S       SETC  'ABC'.", "X")
        + _card("               'DEF'")
        + _card("&N       SETA  10+", "X")
        + _card("               20")
        + "         DC    C'&S.&N'\n"
        "         MEND\n"
        "         BUILD\n"
    )
    stmts = _expand(src)
    assert any(op == "DC" and ops == "C'ABCDEF30'" for _, op, ops in stmts)


# ---------------------------------------------------------------------------
# Bug 17: Preserve space separator on col-16 conditional-assembly continuations
# ---------------------------------------------------------------------------


def test_conditional_assembly_col16_leading_space_preserved() -> None:
    """Leading space at col 16 after col-71 token must not glue AND + NOT into ANDNOT."""
    line1 = _card("         AIF   (&A EQ 1" + " " * 45 + "AND", "X")
    # col 16 is space (index 15), NOT starts at col 17 (index 16)
    line2 = _card("                NOT &B EQ 2).YES")
    tokens = tokenize_hlasm(line1 + line2)
    operands = [t.value for t in tokens if t.type == TokenType.OPERAND]
    assert operands == ["(&A EQ 1" + " " * 45 + "AND NOT &B EQ 2).YES"]

    src = (
        "         MACRO\n"
        "         CHK   &A,&B\n" + line1 + line2 + "         DC    C'NO'\n"
        "         MEXIT\n"
        ".YES     DC    C'YES'\n"
        "         MEND\n"
        "         CHK   1,3\n"
    )
    stmts = _expand(src)
    assert any(op == "DC" and ops == "C'YES'" for _, op, ops in stmts)


# ---------------------------------------------------------------------------
# Bug 18: Paired ampersands (&&) remain doubled in SETC / AIF string expressions
# ---------------------------------------------------------------------------


def test_paired_ampersands_remain_doubled_in_setc_and_aif_strings() -> None:
    """Per HLASM rules, SETC and AIF character strings keep literal && doubled."""
    src = (
        "         MACRO\n"
        "         AMPS  &V\n"
        "         LCLC  &S,&D,&SUB,&MIX\n"
        "&S       SETC  'A&&B'\n"
        "&D       SETC  (2)'X&&Y'\n"
        "&SUB     SETC  'A&&B'(2,2)\n"
        "&MIX     SETC  'A&&&V'\n"
        "         AIF   ('&S' NE 'A&&B').BAD\n"
        "         AIF   (K'&S NE 4).BAD\n"
        "         AIF   ('&D' NE 'X&&YX&&Y').BAD\n"
        "         AIF   (K'&D NE 8).BAD\n"
        "         AIF   ('&SUB' NE '&&').BAD\n"
        "         AIF   ('&MIX' NE 'A&&Z').BAD\n"
        "         DC    C'OK'\n"
        "         DC    C'&S'\n"
        "         MEXIT\n"
        ".BAD     DC    C'BAD'\n"
        "         MEND\n"
        "         AMPS  Z\n"
    )
    stmts = _expand(src)
    dcs = [ops for _, op, ops in stmts if op == "DC"]
    assert dcs == ["C'OK'", "C'A&&B'"]


# ---------------------------------------------------------------------------
# Bug 19: AEJECT and ASPACE treated as no-ops in macro expansion
# ---------------------------------------------------------------------------


def test_aeject_and_aspace_are_noops_in_macro_expansion() -> None:
    """AEJECT and ASPACE listing directives inside a macro must not abort expansion."""
    src = (
        "         MACRO\n"
        "         LISTY &VAL\n"
        "         AEJECT\n"
        "         ASPACE 2\n"
        "         DC    C'&VAL'\n"
        "         MEND\n"
        "         LISTY HELLO\n"
    )
    stmts = _expand(src)
    assert any(op == "DC" and ops == "C'HELLO'" for _, op, ops in stmts)


# ---------------------------------------------------------------------------
# Bug 20: DirectoryMacroLibrary._rank() for extensionless files
# ---------------------------------------------------------------------------


def test_directory_macro_library_ranks_extensionless_files_by_extensions_order(
    tmp_path: Path,
) -> None:
    """Extensionless files must rank at extensions.index(''), not hardcoded 0."""
    (tmp_path / "MYMAC").write_text("EXTLESS\n", encoding="utf-8")
    (tmp_path / "MYMAC.mac").write_text("WITHMAC\n", encoding="utf-8")

    lib_mac_first = DirectoryMacroLibrary([tmp_path], extensions=(".mac", ""))
    assert lib_mac_first.load("MYMAC") == "WITHMAC\n"

    lib_bare_first = DirectoryMacroLibrary([tmp_path], extensions=("", ".mac"))
    assert lib_bare_first.load("MYMAC") == "EXTLESS\n"
