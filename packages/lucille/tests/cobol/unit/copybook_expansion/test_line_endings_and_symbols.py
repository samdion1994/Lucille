"""Copybook expansion: line endings, 8-bit encodings, defined symbols and excluded blocks."""

import json
from unittest.mock import patch

import pytest

from lucille.cobol import parse_cobol_with_expansion
from lucille.cobol.batch import parse_files_with_copybooks
from lucille.cobol.cli.parse import main

# Import modules under test
from lucille.cobol.preprocess import (
    CopybookNotFoundError,
    expand_copybooks,
)
from lucille.cobol.preprocess.copybook_expander import (
    detect_encoding,
    read_file_with_encoding,
)

# ---------------------------------------------------------------------------
# 2. Abbreviated combined conditions nested under a further AND/OR are pinned
#    in tests/cobol/unit/parser/test_audit_findings.py
#    (TestFinding08ConditionTrees).
# ---------------------------------------------------------------------------


def _program_2(ws: str, proc: str, extra_header: str = "") -> str:
    return (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. REG1008.\n"
        + extra_header
        + "       DATA DIVISION.\n"
        + ws
        + "       PROCEDURE DIVISION.\n"
        + proc
    )


class TestCopybookExpansionLineEndings:
    """5. ``copy_statement_parser`` split on ``\\n`` only, so a bare-CR
    (``\\r``) source was one 72-column "record" and its COPY was silently
    not expanded. 6. A copybook wrapping alternative entries in ``>>IF`` /
    ``>>ELSE`` / ``>>END-IF`` had each entry reported as missing its period:
    the validator joined the directive line onto the entry."""

    def test_bare_cr_source_expands_its_copybook(self, tmp_path):
        from lucille.cobol.parser import parse_cobol_with_expansion

        (tmp_path / "REC.cpy").write_text("       01 REC.\n           05 R1 PIC X.\n")
        src = "\r".join(
            [
                "       IDENTIFICATION DIVISION.",
                "       PROGRAM-ID. T.",
                "       DATA DIVISION.",
                "       WORKING-STORAGE SECTION.",
                "       COPY REC.",
                "       PROCEDURE DIVISION.",
                "       MAIN.",
                "           DISPLAY R1.",
                "",
            ]
        )
        result = parse_cobol_with_expansion(
            src, "m.cbl", copybook_paths=[str(tmp_path)], process_conditionals=False
        )
        assert [i.name for i in result.ast.find_all_by_type("CobolDataItem")] == [
            "REC",
            "R1",
        ]
        assert not any("not expanded" in str(w) for w in result.warnings)

    def test_conditional_directives_in_a_copybook_are_not_entries(self, tmp_path):
        from lucille.cobol.parser import parse_cobol_with_expansion

        (tmp_path / "COND.cpy").write_text(
            "       01 COND.\n"
            "      >>IF DBG DEFINED\n"
            "           05 CO-DBG PIC X.\n"
            "      >>ELSE\n"
            "           05 CO-REL PIC X.\n"
            "      >>END-IF\n"
        )
        src = _program_2(
            "       WORKING-STORAGE SECTION.\n       COPY COND.\n",
            "       MAIN.\n           GOBACK.\n",
        )
        result = parse_cobol_with_expansion(
            src, "m.cbl", copybook_paths=[str(tmp_path)]
        )
        assert result.warnings == []
        assert [i.name for i in result.ast.find_all_by_type("CobolDataItem")] == [
            "COND",
            "CO-REL",
        ]


_DBG_MEMBER = (
    "       >>IF DBG DEFINED\n"
    "       01  DBG-REC PIC X.\n"
    "       >>ELSE\n"
    "       01  NODBG-REC PIC X.\n"
    "       >>END-IF\n"
)


_HEADER = (
    "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. P.\n"
    "       DATA DIVISION.\n       WORKING-STORAGE SECTION.\n"
)


def _records(text: str) -> list[str]:
    """The DBG-REC / NODBG-REC entries present in *text*, in line order."""
    found = []
    for line in text.split("\n"):
        words = line.split()
        found += [w for w in words if w in ("DBG-REC", "NODBG-REC")]
    return found


_GUARDED_COPY = (
    _HEADER
    + "       >>IF CICS DEFINED\n"
    + "       COPY DFHAID.\n"
    + "       >>END-IF\n"
    + "       COPY MEM.\n"
    + "       PROCEDURE DIVISION.\n"
    + "           STOP RUN.\n"
)


class TestEightBitCopybookEncoding:
    """A cp1252 / latin-1 copybook (not valid UTF-8, ASCII-shaped) used to be
    detected as ``'ascii'``, so every accented character decoded to U+FFFD
    with a lossy-decode warning -- and failed outright under strict mode."""

    TEXT = "       01  CLIENT-NOM  PIC X(30) VALUE 'CAFÉ QUÉBEC €5'.\n"

    def test_cp1252_detected_and_decoded(self, tmp_path):
        cpy = tmp_path / "LAT.cpy"
        cpy.write_bytes(self.TEXT.encode("cp1252"))
        assert detect_encoding(str(cpy)) == "cp1252"
        assert read_file_with_encoding(str(cpy)) == self.TEXT

    def test_latin1_bytes_cp1252_leaves_undefined(self, tmp_path):
        # 0x81 is undefined in cp1252; latin-1 maps every byte.
        cpy = tmp_path / "RAW.cpy"
        cpy.write_bytes(b"       01  A PIC X VALUE '\x81\xe9'.\n")
        assert detect_encoding(str(cpy)) == "latin-1"
        assert "\xe9" in read_file_with_encoding(str(cpy))

    def test_expansion_keeps_accents_without_warning(self, tmp_path):
        (tmp_path / "LAT.cpy").write_bytes(self.TEXT.encode("cp1252"))
        out = expand_copybooks(
            "       COPY LAT.\n",
            copybook_paths=[str(tmp_path)],
            encoding_errors="strict",
        )
        assert "CAFÉ QUÉBEC €5" in out.expanded_source
        assert not any("Lossy" in w for w in out.statistics.warnings)

    def test_plain_ascii_and_utf8_unchanged(self, tmp_path):
        a = tmp_path / "A.cpy"
        a.write_bytes(b"       01  A PIC X.\n")
        assert detect_encoding(str(a)) in ("utf-8", "ascii")
        u = tmp_path / "U.cpy"
        u.write_bytes(self.TEXT.encode("utf-8"))
        assert detect_encoding(str(u)) == "utf-8"


class TestDefinedSymbolsReachCopybooks:
    """A ``>>DEFINE`` in the program was invisible inside the copybooks it
    COPYs afterwards (the expander handed every member only the caller's
    initial symbols), and ``parse --define X --copybook-path`` / ``expand
    --define X`` pre-processed the program before expansion, so neither the
    program's own ``>>DEFINE`` lines nor (for ``parse``) ``--define`` itself
    reached a member's ``>>IF``."""

    def test_program_define_is_in_effect_in_member(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        src = "       >>DEFINE DBG\n" + _HEADER + "       COPY MEM.\n"
        out = expand_copybooks(
            src, copybook_paths=[str(tmp_path)], process_conditionals=True
        )
        assert _records(out.expanded_source) == ["DBG-REC"]

    def test_define_is_positional_and_not_served_from_cache(self, tmp_path):
        # The same member before, after, and after undefining takes the
        # matching branch each time: the symbols in effect are part of the
        # expansion-cache key.
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        src = (
            _HEADER
            + "       COPY MEM.\n"
            + "       >>DEFINE DBG\n"
            + "       COPY MEM.\n"
            + "       >>DEFINE DBG OFF\n"
            + "       COPY MEM.\n"
        )
        out = expand_copybooks(
            src, copybook_paths=[str(tmp_path)], process_conditionals=True
        )
        assert _records(out.expanded_source) == ["NODBG-REC", "DBG-REC", "NODBG-REC"]

    def test_member_define_reaches_its_nested_copy(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        (tmp_path / "OUTER.cpy").write_text("       >>DEFINE DBG\n       COPY MEM.\n")
        out = expand_copybooks(
            _HEADER + "       COPY OUTER.\n",
            copybook_paths=[str(tmp_path)],
            process_conditionals=True,
        )
        assert _records(out.expanded_source) == ["DBG-REC"]

    def test_caller_symbols_still_apply(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        out = expand_copybooks(
            _HEADER + "       COPY MEM.\n",
            copybook_paths=[str(tmp_path)],
            process_conditionals=True,
            defined_symbols={"DBG": "TRUE"},
        )
        assert _records(out.expanded_source) == ["DBG-REC"]

    def _run_cli(self, capsys, *argv):
        with patch("sys.argv", ["lucille cobol", "--no-config", *argv]):
            try:
                main()
            except SystemExit as exc:
                assert not exc.code
        return capsys.readouterr().out

    def test_cli_parse_define_reaches_member(self, tmp_path, capsys):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        prog = tmp_path / "P.cbl"
        prog.write_text(
            _HEADER
            + "       COPY MEM.\n       PROCEDURE DIVISION.\n           STOP RUN.\n"
        )
        out = self._run_cli(
            capsys,
            "parse",
            str(prog),
            "--copybook-path",
            str(tmp_path),
            "--define",
            "DBG",
            "--compact",
        )
        assert '"DBG-REC"' in out
        assert '"NODBG-REC"' not in out

    def test_cli_expand_program_define_reaches_member(self, tmp_path, capsys):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        prog = tmp_path / "P.cbl"
        prog.write_text("       >>DEFINE DBG\n" + _HEADER + "       COPY MEM.\n")
        out = self._run_cli(
            capsys,
            "expand",
            str(prog),
            "--copybook-path",
            str(tmp_path),
            "--define",
            "OTHER",
            "--compact",
        )
        assert _records(json.loads(out)["expanded_source"]) == ["DBG-REC"]


class TestCopyInExcludedConditionalBlock:
    """A COPY inside an excluded ``>>IF`` block was resolved anyway: the
    expander ran before the parser's directive pass, so a member that exists
    only for the other branch (``COPY DFHAID`` under ``>>IF CICS DEFINED``)
    failed the whole parse with CopybookNotFoundError."""

    def test_parse_cobol_with_expansion_skips_excluded_copy(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        result = parse_cobol_with_expansion(
            _GUARDED_COPY, "P.cbl", copybook_paths=[str(tmp_path)]
        )
        assert result.ast is not None
        assert not result.errors
        assert "NODBG-REC" in result.ast.to_json()

    def test_batch_expands_instead_of_falling_back(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        prog = tmp_path / "P.cbl"
        prog.write_text(_GUARDED_COPY)
        [res] = parse_files_with_copybooks([prog], copybook_paths=[str(tmp_path)])
        assert res.result is not None
        # The member was really expanded (the old fallback parsed the raw,
        # unexpanded source after DFHAID failed to resolve).
        assert "NODBG-REC" in res.result.ast.to_json()

    def test_cli_parse_with_copybook_path(self, tmp_path, capsys):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        prog = tmp_path / "P.cbl"
        prog.write_text(_GUARDED_COPY)
        argv = ["parse", str(prog), "--copybook-path", str(tmp_path), "--compact"]
        with patch("sys.argv", ["lucille cobol", "--no-config", *argv]):
            try:
                main()
            except SystemExit as exc:
                assert not exc.code
        assert '"NODBG-REC"' in capsys.readouterr().out

    def test_defined_symbol_still_selects_the_copy(self, tmp_path):
        (tmp_path / "MEM.cpy").write_text(_DBG_MEMBER)
        with pytest.raises(CopybookNotFoundError, match="DFHAID"):
            parse_cobol_with_expansion(
                _GUARDED_COPY,
                "P.cbl",
                copybook_paths=[str(tmp_path)],
                defined_symbols={"CICS": "TRUE"},
            )
