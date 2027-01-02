"""Targeted regression and branch-coverage tests for ``lucille.workspace.lsp``."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from lucille.cobol import api as cobol_api
from lucille.jcl import api as jcl_api
from lucille.workspace.lsp.cli import main as lsp_cli_main
from lucille.workspace.lsp.cobol_features import (
    analyze_cobol,
    cobol_code_lenses,
    cobol_completions,
    cobol_definition,
    cobol_diagnostics,
    cobol_document_symbols,
    cobol_formatting,
    cobol_hover,
    cobol_prepare_rename,
    cobol_references,
    cobol_rename,
)
from lucille.workspace.lsp.documents import (
    LANG_COBOL,
    LANG_HLASM,
    LANG_JCL,
    LANG_PL1,
    LANG_UNKNOWN,
    DocumentStore,
    OpenDocument,
    is_copybook_path,
)
from lucille.workspace.lsp.other_languages import (
    other_definition,
    other_diagnostics,
    other_document_symbols,
    other_hover,
)
from lucille.workspace.lsp.protocol import (
    ENC_UTF8,
    ENC_UTF16,
    ENC_UTF32,
    ERR_INTERNAL,
    ERR_INVALID_REQUEST,
    ERR_PARSE,
    ERR_SERVER_NOT_INITIALIZED,
    LspFramingError,
    LspJsonError,
    col_to_lsp_char,
    lsp_char_to_col,
    make_error,
    path_to_uri,
    read_lsp_message,
    uri_to_path,
    write_lsp_message,
)
from lucille.workspace.lsp.server import LspServer
from lucille.workspace.lsp.workspace_index import WorkspaceIndex


def _frame(messages: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    for msg in messages:
        write_lsp_message(buf, msg)
    return buf.getvalue()


def _read_all(raw: bytes) -> list[dict[str, Any]]:
    stream = io.BytesIO(raw)
    out: list[dict[str, Any]] = []
    while True:
        msg = read_lsp_message(stream)
        if msg is None:
            break
        out.append(msg)
    return out


def _apply_lsp_edits(text: str, edits: list[dict[str, Any]]) -> str:
    store = DocumentStore()
    uri = "file:///tmp/edit.cbl"
    store.open(uri, "cobol", 1, text)
    ordered = sorted(
        edits,
        key=lambda e: (
            e["range"]["start"]["line"],
            e["range"]["start"]["character"],
        ),
        reverse=True,
    )
    for edit in ordered:
        store.change(
            uri,
            2,
            [{"range": edit["range"], "text": edit["newText"]}],
        )
    doc = store.get(uri)
    assert doc is not None
    return doc.text


def _make_doc(
    text: str,
    *,
    path: Path | None = None,
    language: str = LANG_COBOL,
    encoding: str = ENC_UTF16,
) -> OpenDocument:
    uri = path_to_uri(path) if path is not None else "untitled:1"
    return OpenDocument(
        uri=uri,
        path=path,
        language=language,
        language_id=language,
        version=1,
        text=text,
        position_encoding=encoding,
    )


class TestFormattingGuardsAndEofRange:
    def test_formats_clean_program_with_exact_eof_range(self, tmp_path: Path) -> None:
        clean_with_nl = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. CLEAN1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY 'HI'\n"
            "           STOP RUN.\n"
        )
        p = tmp_path / "CLEAN1.cbl"
        p.write_text(clean_with_nl, encoding="utf-8")
        doc = _make_doc(clean_with_nl, path=p)
        edits = cobol_formatting(doc, WorkspaceIndex(tmp_path))
        if edits:
            assert edits[0]["range"]["end"] == {"line": len(doc.lines), "character": 0}
            applied = _apply_lsp_edits(clean_with_nl, edits)
            assert "PROGRAM-ID. CLEAN1." in applied
            # Second format on already-formatted text is a no-op
            doc2 = _make_doc(applied, path=p)
            assert cobol_formatting(doc2, WorkspaceIndex(tmp_path)) == []

        # Without trailing newline: end range is last line + last col
        no_nl = clean_with_nl.rstrip("\n")
        doc_no_nl = _make_doc(no_nl, path=p)
        edits_no_nl = cobol_formatting(doc_no_nl, WorkspaceIndex(tmp_path))
        if edits_no_nl:
            assert edits_no_nl[0]["range"]["end"] == {
                "line": len(doc_no_nl.lines) - 1,
                "character": len(doc_no_nl.lines[-1]),
            }

    @pytest.mark.parametrize(
        "source",
        [
            # Fixed-format comment line
            (
                "       IDENTIFICATION DIVISION.\n"
                "      * KEEP THIS COMMENT\n"
                "       PROGRAM-ID. C1.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            # Debug line (col 7 = D)
            (
                "       IDENTIFICATION DIVISION.\n"
                "      D    DISPLAY 'DEBUG'.\n"
                "       PROGRAM-ID. C2.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            # Inline *> comment
            (
                "IDENTIFICATION DIVISION.\n"
                "PROGRAM-ID. C3. *> inline comment\n"
                "PROCEDURE DIVISION.\n"
                "STOP RUN.\n"
            ),
            # Compiler directive (*CBL / >>SOURCE / CBL)
            (
                "*CBL LIST\n"
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. C4.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            (
                "       >>SOURCE FORMAT FREE\n"
                "IDENTIFICATION DIVISION.\n"
                "PROGRAM-ID. C5.\n"
                "PROCEDURE DIVISION.\n"
                "STOP RUN.\n"
            ),
            # COPY statement (must not inline expanded copybook)
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. C6.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       COPY MYCOPY.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            # EXEC SQL INCLUDE
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. C7.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "           EXEC SQL INCLUDE SQLCA END-EXEC.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            # SCREEN SECTION
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. C8.\n"
                "       DATA DIVISION.\n"
                "       SCREEN SECTION.\n"
                "       01 SCR-1.\n"
                "          05 LINE 1 COL 1 VALUE 'HI'.\n"
                "       PROCEDURE DIVISION.\n"
                "       STOP RUN.\n"
            ),
            # Ambiguous NEXT SENTENCE inside IF ... END-IF
            (
                "       IDENTIFICATION DIVISION.\n"
                "       PROGRAM-ID. C9.\n"
                "       DATA DIVISION.\n"
                "       WORKING-STORAGE SECTION.\n"
                "       01 WS-A PIC 9.\n"
                "       PROCEDURE DIVISION.\n"
                "       MAIN-PARA.\n"
                "           IF WS-A = 1\n"
                "              NEXT SENTENCE\n"
                "           END-IF\n"
                "           DISPLAY 'A'\n"
                "           DISPLAY 'B'.\n"
            ),
        ],
    )
    def test_refuses_lossy_formatting(self, tmp_path: Path, source: str) -> None:
        (tmp_path / "MYCOPY.cpy").write_text(
            "       01 WS-C PIC X.\n", encoding="utf-8"
        )
        p = tmp_path / "LOSSY.cbl"
        p.write_text(source, encoding="utf-8")
        doc = _make_doc(source, path=p)
        assert cobol_formatting(doc, WorkspaceIndex(tmp_path)) == []

    def test_formatting_empty_and_exception_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. F1.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n"
        )
        p = tmp_path / "F1.cbl"
        p.write_text(src, encoding="utf-8")
        doc = _make_doc(src, path=p)

        def boom(*_a: Any, **_kw: Any) -> str:
            raise RuntimeError("format boom")

        monkeypatch.setattr(cobol_api, "format_program", boom)
        assert cobol_formatting(doc, WorkspaceIndex(tmp_path)) == []

        # Warnings on ParseResult also refuse formatting
        doc2 = _make_doc(src, path=p)
        bundle = analyze_cobol(doc2, WorkspaceIndex(tmp_path))
        bundle.parse_result.warnings.append("some parser warning")
        assert cobol_formatting(doc2, WorkspaceIndex(tmp_path)) == []


class TestSuppressionsOffsetsAndParseErrors:
    def test_live_buffer_suppressions_and_severity_overrides(
        self, tmp_path: Path
    ) -> None:
        disk_text = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SUP1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-UNUSED PIC X(5).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n"
        )
        p = tmp_path / "SUP1.cbl"
        p.write_text(disk_text, encoding="utf-8")
        (tmp_path / "lucille.toml").write_text(
            '[cobol.lint.severity]\nunused-variables = "error"\n',
            encoding="utf-8",
        )
        idx = WorkspaceIndex(tmp_path)

        # Without suppression, finding is reported as error (via config override)
        # and fixed-format column is shifted by +7 (col >= 7, not in cols 1-6).
        doc_unsup = _make_doc(disk_text, path=p)
        diags = cobol_diagnostics(doc_unsup, idx)
        unused = [d for d in diags if d["code"] == "unused-variables"]
        assert unused
        assert unused[0]["severity"] == 1  # overridden to error
        assert unused[0]["range"]["start"]["line"] == 4
        assert unused[0]["range"]["start"]["character"] >= 7

        # Now add inline suppression ONLY in the live buffer (stale disk has none).
        live_text = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. SUP1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "      * cobol-lint: disable-next-line unused-variables\n"
            "       01 WS-UNUSED PIC X(5).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           STOP RUN.\n"
        )
        doc_live = _make_doc(live_text, path=p)
        diags_live = cobol_diagnostics(doc_live, idx)
        assert not [d for d in diags_live if d["code"] == "unused-variables"]

    def test_free_format_directive_resets_column_offset(self, tmp_path: Path) -> None:
        cpy = tmp_path / "HELPER.cpy"
        cpy.write_text("       01 WS-H PIC X.\n", encoding="utf-8")
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. MIX1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY HELPER.\n"
            "       >>SOURCE FORMAT FREE\n"
            "01 WS-FREE-UNUSED PIC X(3).\n"
            "       PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    STOP RUN.\n"
        )
        p = tmp_path / "MIX1.cbl"
        p.write_text(src, encoding="utf-8")
        doc = _make_doc(src, path=p)
        diags = cobol_diagnostics(doc, WorkspaceIndex(tmp_path))
        free_unused = [
            d
            for d in diags
            if d["code"] == "unused-variables" and "WS-FREE-UNUSED" in d["message"]
        ]
        assert free_unused
        assert free_unused[0]["range"]["start"]["line"] == 6
        assert free_unused[0]["range"]["start"]["character"] < 7

    def test_parse_error_lines_for_all_four_languages(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 1. COBOL program syntax error on line 5 (0-based 4), not line 0
        bad_cbl = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. BADSYN.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           MOVE TO .\n"
            "           STOP RUN.\n"
        )
        p_cbl = tmp_path / "BADSYN.cbl"
        p_cbl.write_text(bad_cbl, encoding="utf-8")
        cbl_doc = _make_doc(bad_cbl, path=p_cbl)
        cbl_diags = cobol_diagnostics(cbl_doc, WorkspaceIndex(tmp_path))
        parse_diags = [d for d in cbl_diags if d["code"] in ("parse", "parse-error")]
        assert parse_diags
        assert parse_diags[0]["range"]["start"]["line"] == 4
        assert parse_diags[0]["range"]["start"]["character"] >= 7

        # Raw parse error fallback when LintAnalyzer raises & source_map maps lines
        def boom(*_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("lint boom")

        monkeypatch.setattr(cobol_api.LintAnalyzer, "analyze", boom)
        cbl_doc.cache.clear()
        bundle = analyze_cobol(cbl_doc, WorkspaceIndex(tmp_path))
        bundle.source_map = {
            5: (str(p_cbl), 5),
            99: (str(tmp_path / "OTHER.cpy"), 2),
        }
        raw_diags = cobol_diagnostics(cbl_doc, WorkspaceIndex(tmp_path))
        assert raw_diags
        assert raw_diags[0]["range"]["start"]["line"] == 4
        assert raw_diags[0]["range"]["start"]["character"] >= 7

        # 2. Wrapped COBOL copybook parse error preserves line number & +7 shift
        bad_cpy = "       01 GOOD-REC.\n          05 BAD-FIELD PIC ???.\n"
        p_cpy = tmp_path / "BAD.cpy"
        p_cpy.write_text(bad_cpy, encoding="utf-8")
        cpy_doc = _make_doc(bad_cpy, path=p_cpy)
        cpy_bundle = analyze_cobol(cpy_doc, WorkspaceIndex(tmp_path))
        assert cpy_bundle.wrapped is True
        if cpy_bundle.parse_result.errors:
            cpy_diags = cobol_diagnostics(cpy_doc, WorkspaceIndex(tmp_path))
            assert cpy_diags[0]["range"]["start"]["line"] == 1
            assert cpy_diags[0]["range"]["start"]["character"] >= 7

        # 3. JCL recoverable SkippedStatement keeps actual line (not 0) & message
        bad_jcl = (
            "//J1      JOB (ACCT),CLASS=A\n"
            "//STEP1   EXEC PGM=IEFBR14\n"
            "//DD1     DD DSN=(UNCLOSED\n"
            "//STEP2   EXEC PGM=IEFBR14\n"
        )
        jcl_doc = _make_doc(bad_jcl, path=tmp_path / "BAD.jcl", language=LANG_JCL)
        jcl_diags = other_diagnostics(jcl_doc)
        jcl_parse = [d for d in jcl_diags if d["code"] == "JCL-PARSE"]
        assert jcl_parse
        assert jcl_parse[0]["range"]["start"]["line"] == 2
        assert "Unmatched" in jcl_parse[0]["message"]

        # 4. JCL fatal JCLParseError is reported, not swallowed
        def raise_jcl(*_a: Any, **_kw: Any) -> Any:
            raise jcl_api.JCLParseError("Fatal job card error", line_number=3)

        monkeypatch.setattr(jcl_api, "parse_jcl_recovering", raise_jcl)
        fatal_doc = _make_doc(
            "bad\njcl\ncard\n", path=tmp_path / "F.jcl", language=LANG_JCL
        )
        fatal_diags = other_diagnostics(fatal_doc)
        assert len(fatal_diags) == 1
        assert fatal_diags[0]["code"] == "JCL-PARSE"
        assert fatal_diags[0]["range"]["start"]["line"] == 2
        assert "Fatal job card error" in fatal_diags[0]["message"]

        # 5. PL/I ParseError with line_number/column (not .location) maps to exact line/col
        from lucille.core.errors import ParseError as CoreParseError

        pli_doc = _make_doc(
            "P1: PROC;\n  DCL X FIXED;\n  CALL FOO;\nEND P1;\n",
            path=tmp_path / "BAD.pli",
            language=LANG_PL1,
        )
        pli_res = other_diagnostics(pli_doc)
        assert pli_res == []
        pli_doc.cache["pl1"].errors.append(
            CoreParseError("Bad PL/I token", line_number=3, column=3)
        )
        pli_diags = other_diagnostics(pli_doc)
        assert len(pli_diags) == 1
        assert pli_diags[0]["range"]["start"] == {"line": 2, "character": 2}
        assert pli_diags[0]["message"] == "Bad PL/I token"

        # 6. HLASM ParseError with line_number/column maps to exact line/col
        asm_doc = _make_doc(
            "P1 CSECT\n   LR 1,2\n   DC C'X'\n   END\n",
            path=tmp_path / "BAD.asm",
            language=LANG_HLASM,
        )
        assert other_diagnostics(asm_doc) == []
        asm_doc.cache["asm"].errors.append(
            CoreParseError("Bad HLASM op", line_number=3, column=4)
        )
        asm_diags = other_diagnostics(asm_doc)
        assert len(asm_diags) == 1
        assert asm_diags[0]["range"]["start"] == {"line": 2, "character": 3}
        assert asm_diags[0]["message"] == "Bad HLASM op"


class TestRenameFixedFormatAndGuards:
    def test_rename_preserves_fixed_format_cols_73_to_80(self, tmp_path: Path) -> None:
        def pad72(code: str, stamp: str) -> str:
            return code.ljust(72) + stamp

        src = (
            "\n".join(
                [
                    pad72("       IDENTIFICATION DIVISION.", "STAMP001"),
                    pad72("       PROGRAM-ID. RENSTAMP.", "STAMP002"),
                    pad72("       DATA DIVISION.", "STAMP003"),
                    pad72("       WORKING-STORAGE SECTION.", "STAMP004"),
                    pad72("       01 WS-AMOUNT PIC 9(5).", "STAMP005"),
                    pad72("       PROCEDURE DIVISION.", "STAMP006"),
                    pad72("       MAIN-PARA.", "STAMP007"),
                    pad72("           MOVE 1 TO WS-AMOUNT", "STAMP008"),
                    pad72("           STOP RUN.", "STAMP009"),
                ]
            )
            + "\n"
        )
        p = tmp_path / "RENSTAMP.cbl"
        p.write_text(src, encoding="utf-8")
        idx = WorkspaceIndex(tmp_path)

        # Shortening WS-AMOUNT -> WS-A must keep STAMP005 & STAMP008 pinned at col 73 (index 72)
        doc = _make_doc(src, path=p)
        edit, err = cobol_rename(doc, 7, 23, "WS-A", idx)
        assert err is None and edit is not None
        shortened = _apply_lsp_edits(src, edit["changes"][doc.uri])
        s_lines = shortened.splitlines()
        assert s_lines[4][72:] == "STAMP005"
        assert s_lines[7][72:] == "STAMP008"
        assert "WS-A" in s_lines[4][:72]
        assert "WS-A" in s_lines[7][:72]

        # Lengthening WS-AMOUNT -> WS-AMOUNT-TOTAL must also keep stamps at col 73
        edit2, err2 = cobol_rename(doc, 7, 23, "WS-AMOUNT-TOTAL", idx)
        assert err2 is None and edit2 is not None
        lengthened = _apply_lsp_edits(src, edit2["changes"][doc.uri])
        l_lines = lengthened.splitlines()
        assert l_lines[4][72:] == "STAMP005"
        assert l_lines[7][72:] == "STAMP008"

    def test_rename_rejects_wrapped_copybook_copybook_origin_and_duplicates(
        self, tmp_path: Path
    ) -> None:
        cpy = tmp_path / "CUST.cpy"
        cpy_text = "       01 CUST-ID PIC 9(6).\n"
        cpy.write_text(cpy_text, encoding="utf-8")
        prog = tmp_path / "USECUST.cbl"
        prog_text = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. USECUST.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUST.\n"
            "       01 REC-A.\n"
            "          05 AMT PIC 9(3).\n"
            "       01 REC-B.\n"
            "          05 AMT PIC X(10).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY CUST-ID\n"
            "           DISPLAY AMT OF REC-B\n"
            "           STOP RUN.\n"
        )
        prog.write_text(prog_text, encoding="utf-8")
        idx = WorkspaceIndex(tmp_path)

        # Wrapped copybook fragment rejected
        cpy_doc = _make_doc(cpy_text, path=cpy)
        assert cobol_prepare_rename(cpy_doc, 0, 12, idx) is None
        edit, err = cobol_rename(cpy_doc, 0, 12, "NEW-ID", idx)
        assert edit is None and err is not None

        # Copybook-origin symbol rejected in prepareRename and rename
        prog_doc = _make_doc(prog_text, path=prog)
        assert cobol_prepare_rename(prog_doc, 11, 21, idx) is None
        edit_c, err_c = cobol_rename(prog_doc, 11, 21, "NEW-CUST-ID", idx)
        assert edit_c is None and err_c is not None

        # Duplicate / ambiguous symbol AMT rejected
        assert cobol_prepare_rename(prog_doc, 6, 14, idx) is None
        edit_d, err_d = cobol_rename(prog_doc, 6, 14, "NEW-AMT", idx)
        assert edit_d is None and err_d is not None

        # No symbol under cursor / comment rejected
        assert cobol_prepare_rename(prog_doc, 0, 0, idx) is None
        edit_n, err_n = cobol_rename(prog_doc, 0, 0, "X", idx)
        assert edit_n is None and err_n is not None


class TestLifecycleProtocolEncodingsAndUris:
    def test_lifecycle_gates_and_json_error_recovery(self) -> None:
        # 1. Pre-initialize request -> -32002; pre-init notification dropped
        # 2. Malformed JSON -> -32700, server stays alive
        # 3. Non-object JSON ([]) -> -32600, server stays alive
        # 4. Request with missing method -> -32600
        # 5. Initialize (with utf-8 encoding) succeeds; second initialize -> -32600
        # 6. Shutdown succeeds; post-shutdown request -> -32600; post-shutdown notif dropped
        # 7. Exit returns 0
        bad_json_body = b"{{{bad"
        arr_body = b"[]"
        raw = (
            _frame(
                [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "workspace/symbol",
                        "params": {},
                    },
                    {
                        "jsonrpc": "2.0",
                        "method": "textDocument/didOpen",
                        "params": {
                            "textDocument": {
                                "uri": "file:///tmp/pre.cbl",
                                "languageId": "cobol",
                                "version": 1,
                                "text": "",
                            }
                        },
                    },
                ]
            )
            + f"Content-Length: {len(bad_json_body)}\r\n\r\n".encode("ascii")
            + bad_json_body
            + f"Content-Length: {len(arr_body)}\r\n\r\n".encode("ascii")
            + arr_body
            + _frame(
                [
                    {"jsonrpc": "2.0", "id": 2, "params": {}},
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "initialize",
                        "params": {
                            "capabilities": {
                                "general": {"positionEncodings": ["utf-8", "utf-16"]}
                            }
                        },
                    },
                    {"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "id": 5, "method": "shutdown", "params": None},
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "workspace/symbol",
                        "params": {},
                    },
                    {
                        "jsonrpc": "2.0",
                        "method": "workspace/didChangeConfiguration",
                        "params": {},
                    },
                    {"jsonrpc": "2.0", "method": "exit", "params": None},
                ]
            )
        )
        out = io.BytesIO()
        server = LspServer(io.BytesIO(raw), out)
        assert server.run() == 0
        replies = _read_all(out.getvalue())
        # No diagnostics published from dropped pre-init didOpen
        assert not [
            r for r in replies if r.get("method") == "textDocument/publishDiagnostics"
        ]
        by_id = {r["id"]: r for r in replies if r.get("id") is not None}
        null_id_errs = [
            r["error"]["code"] for r in replies if r.get("id") is None and "error" in r
        ]
        assert by_id[1]["error"]["code"] == ERR_SERVER_NOT_INITIALIZED
        assert ERR_PARSE in null_id_errs
        assert ERR_INVALID_REQUEST in null_id_errs
        assert by_id[2]["error"]["code"] == ERR_INVALID_REQUEST
        assert by_id[3]["result"]["capabilities"]["positionEncoding"] == ENC_UTF8
        assert by_id[4]["error"]["code"] == ERR_INVALID_REQUEST
        assert by_id[5]["result"] is None
        assert by_id[6]["error"]["code"] == ERR_INVALID_REQUEST

    def test_mid_header_eof_and_internal_error_handling(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(LspFramingError, match="unexpected EOF"):
            read_lsp_message(io.BytesIO(b"Content-Length: 10\r\n"))
        with pytest.raises(LspJsonError):
            read_lsp_message(io.BytesIO(b"Content-Length: 2\r\n\r\n[]"))
        err_with_data = make_error(1, ERR_INTERNAL, "boom", data={"k": "v"})
        assert err_with_data["error"]["data"] == {"k": "v"}

        # Unhandled exception in request handler -> ERR_INTERNAL; in notification -> swallowed
        raw = _frame(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "workspace/symbol", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "method": "workspace/didChangeConfiguration",
                    "params": {},
                },
                {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        out = io.BytesIO()
        server = LspServer(io.BytesIO(raw), out)
        monkeypatch.setattr(
            server._index,
            "search_symbols",
            lambda _q: (_ for _ in ()).throw(RuntimeError("search boom")),
        )
        monkeypatch.setattr(
            server._index,
            "refresh",
            lambda: (_ for _ in ()).throw(RuntimeError("refresh boom")),
        )
        assert server.run() == 0
        replies = _read_all(out.getvalue())
        by_id = {r["id"]: r for r in replies if "id" in r}
        assert by_id[2]["error"]["code"] == ERR_INTERNAL

    def test_utf16_utf8_utf32_and_clamped_incremental_edits(self) -> None:
        line = "A😀BéC"
        # Python indices: A=0, 😀=1, B=2, é=3, C=4
        # UTF-16 units:   A=0, 😀=1..3, B=3, é=4, C=5
        assert col_to_lsp_char(line, 2, ENC_UTF16) == 3
        assert col_to_lsp_char(line, 4, ENC_UTF16) == 5
        assert lsp_char_to_col(line, 3, ENC_UTF16) == 2
        assert lsp_char_to_col(line, 2, ENC_UTF16) == 1  # mid-surrogate clamps cleanly
        assert lsp_char_to_col(line, 99, ENC_UTF16) == len(line)
        assert lsp_char_to_col(line, -1, ENC_UTF16) == 0

        # UTF-8 bytes: A=0, 😀=1..5, B=5, é=6..8, C=8
        assert col_to_lsp_char(line, 2, ENC_UTF8) == 5
        assert lsp_char_to_col(line, 5, ENC_UTF8) == 2
        assert lsp_char_to_col(line, 3, ENC_UTF8) == 1  # mid-codepoint
        assert lsp_char_to_col(line, 99, ENC_UTF8) == len(line)

        # UTF-32 codepoints
        assert col_to_lsp_char(line, 2, ENC_UTF32) == 2
        assert lsp_char_to_col(line, 2, ENC_UTF32) == 2

        # Incremental edit with CRLF and out-of-range character does NOT split \r\n
        store = DocumentStore(ENC_UTF16)
        uri = "file:///tmp/crlf.cbl"
        store.open(uri, "cobol", 1, "LINE1\r\nLINE2\r\n")
        doc = store.change(
            uri,
            2,
            [
                {
                    "range": {
                        "start": {"line": 0, "character": 99},
                        "end": {"line": 0, "character": 120},
                    },
                    "text": "!",
                }
            ],
        )
        assert doc is not None
        assert doc.text == "LINE1!\r\nLINE2\r\n"

        # Non-BMP UTF-16 word_at + out-of-bounds incremental change clamping
        doc_u = store.open("file:///tmp/u.cbl", "cobol", 1, "😀 WS-VAR\n")
        assert doc_u.word_at(0, 4) == ("WS-VAR", 2, 8)
        assert doc_u.to_lsp_range(0, 2, 0, 8) == {
            "start": {"line": 0, "character": 3},
            "end": {"line": 0, "character": 9},
        }
        # Out-of-bounds negative & past-end lines
        doc_u = store.change(
            "file:///tmp/u.cbl",
            2,
            [
                {
                    "range": {
                        "start": {"line": 5, "character": 0},
                        "end": {"line": -1, "character": 0},
                    },
                    "text": "TAIL",
                }
            ],
        )
        assert doc_u is not None and doc_u.text.endswith("TAIL")
        assert is_copybook_path(None) is False
        assert doc_u.lsp_to_py_col(99, 5) == 5
        assert doc_u.py_to_lsp_col(99, 5) == 5

    def test_windows_and_unc_uri_handling(self) -> None:
        assert uri_to_path("FILE:///tmp/a.cbl") == Path("/tmp/a.cbl")
        assert uri_to_path("file://C:/repo/A.cbl") == Path("C:/repo/A.cbl")
        assert uri_to_path("file:///C:/repo/A.cbl") == Path("C:/repo/A.cbl")
        assert uri_to_path("file://server/share/A.cbl") == Path("//server/share/A.cbl")
        assert uri_to_path("file://localhost/tmp/a.cbl") == Path("/tmp/a.cbl")
        assert uri_to_path("file://") is None

    def test_cli_verbose_stderr_and_bad_args(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        payload = _frame(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload)))
        monkeypatch.setattr("sys.stdout", io.TextIOWrapper(io.BytesIO()))
        assert lsp_cli_main(["--verbose"]) == 0
        assert lsp_cli_main(["--unknown-flag-xyz"]) == 2


class TestWorkspaceIndexAndMultiRoot:
    def test_symlink_cycle_copybook_precedence_and_incremental_updates(
        self, tmp_path: Path
    ) -> None:
        dir_z = tmp_path / "z_first"
        dir_a = tmp_path / "a_second"
        dir_b = tmp_path / "b_discovered"
        dir_z.mkdir()
        dir_a.mkdir()
        dir_b.mkdir()
        (dir_z / "DUP.cpy").write_text("       01 Z-REC PIC X.\n", encoding="utf-8")
        (dir_a / "DUP.cpy").write_text("       01 A-REC PIC X.\n", encoding="utf-8")
        (dir_b / "ONLYB.cpy").write_text("       01 B-REC PIC X.\n", encoding="utf-8")
        (dir_z / "EXTLESS").write_text("       01 EXT-REC PIC X.\n", encoding="utf-8")
        # Symlink cycle must not cause infinite loop
        (dir_a / "loop").symlink_to(tmp_path)
        (tmp_path / "lucille.toml").write_text(
            '[cobol.project]\ncopybook_path = ["z_first", "a_second"]\n',
            encoding="utf-8",
        )

        idx = WorkspaceIndex(tmp_path)
        paths = idx.copybook_paths()
        assert paths.index(str(dir_z.resolve())) < paths.index(str(dir_a.resolve()))
        assert paths.index(str(dir_a.resolve())) < paths.index(str(dir_b.resolve()))
        assert idx.resolve_copybook("DUP") == (dir_z / "DUP.cpy").resolve()
        # Cached extensionless lookup
        assert idx.resolve_copybook("EXTLESS") == (dir_z / "EXTLESS").resolve()
        assert idx.resolve_copybook("NO_SUCH_MEMBER") is None
        assert idx.resolve_program("") is None
        assert idx.resolve_proc("") is None

        # Incremental watched file updates: empty -> False; create -> True; delete -> True; config -> True
        assert idx.update_changes([]) is False
        new_prog = tmp_path / "NEWPGM.cbl"
        new_prog.write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. NEWPGM.\n",
            encoding="utf-8",
        )
        assert idx.update_changes([{"uri": path_to_uri(new_prog), "type": 1}]) is True
        assert idx.resolve_program("NEWPGM") == new_prog.resolve()

        new_prog.unlink()
        assert idx.update_changes([{"uri": path_to_uri(new_prog), "type": 3}]) is True
        assert idx.resolve_program("NEWPGM") is None

        assert (
            idx.update_changes(
                [{"uri": path_to_uri(tmp_path / "lucille.toml"), "type": 2}]
            )
            is True
        )

    def test_multi_root_workspace_folders_and_config_change_republishes(
        self, tmp_path: Path
    ) -> None:
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()
        p1 = r1 / "ONE.cbl"
        p2 = r2 / "TWO.cbl"
        p1.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. ONE.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 WS-U PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       STOP RUN.\n",
            encoding="utf-8",
        )
        p2.write_text(
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. TWO.\n"
            "       PROCEDURE DIVISION.\n"
            "       STOP RUN.\n",
            encoding="utf-8",
        )
        raw = _frame(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "workspaceFolders": [
                            {"uri": path_to_uri(r1), "name": "r1"},
                            {"uri": path_to_uri(r2), "name": "r2"},
                        ]
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": path_to_uri(p1),
                            "languageId": "cobol",
                            "version": 1,
                            "text": p1.read_text(encoding="utf-8"),
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "workspace/symbol",
                    "params": {"query": ""},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "workspace/didChangeConfiguration",
                    "params": {},
                },
                {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        out = io.BytesIO()
        server = LspServer(io.BytesIO(raw), out)
        assert server.run() == 0
        replies = _read_all(out.getvalue())
        by_id = {r["id"]: r for r in replies if "id" in r}
        names = {s["name"] for s in by_id[2]["result"]}
        assert {"ONE", "TWO"} <= names
        diags = [
            r for r in replies if r.get("method") == "textDocument/publishDiagnostics"
        ]
        # One from didOpen + one republished from didChangeConfiguration
        assert len(diags) == 2


class TestLanguageEdgeCasesAndDisambiguation:
    def test_unwrapped_procedural_copybook_has_no_wrapper_offset(
        self, tmp_path: Path
    ) -> None:
        proc_cpy = tmp_path / "PROCCPY.cpy"
        text = "       MY-PROC.\n           MOVE 1 TO WS-A.\n"
        proc_cpy.write_text(text, encoding="utf-8")
        doc = _make_doc(text, path=proc_cpy)
        bundle = analyze_cobol(doc, WorkspaceIndex(tmp_path))
        assert bundle.is_copybook is True
        assert bundle.wrapped is False

    def test_cobol_comments_literals_disambiguation_and_same_line_refs(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "CUST.cpy").write_text("       01 C-X PIC X.\n", encoding="utf-8")
        (tmp_path / "SUBP.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. SUBP.\n       PROCEDURE DIVISION.\n       GOBACK.\n",
            encoding="utf-8",
        )
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. DISAMB.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       01 REC-A.\n"
            "          05 AMT PIC 9(3).\n"
            "       01 REC-B.\n"
            "          05 AMT PIC X(10).\n"
            "       01 WS-X PIC 9(4).\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-PARA.\n"
            "      *    COPY CUST CALL 'SUBP' WS-X\n"
            "           DISPLAY 'COPY CUST' 'WS-X'\n"
            "           ADD WS-X TO WS-X\n"
            "           MOVE 'HELLO' TO AMT OF REC-B\n"
            "           STOP RUN.\n"
        )
        p = tmp_path / "DISAMB.cbl"
        p.write_text(src, encoding="utf-8")
        idx = WorkspaceIndex(tmp_path)
        doc = _make_doc(src, path=p)

        # Comment line must NOT trigger hover, definition, or references
        assert cobol_hover(doc, 11, 17, idx) is None
        assert cobol_definition(doc, 11, 17, idx) == []
        assert cobol_references(doc, 11, 34, True, idx) == []

        # String literal 'COPY CUST' / 'WS-X' must NOT trigger hover/def/refs
        assert cobol_hover(doc, 12, 26, idx) is None
        assert cobol_definition(doc, 12, 26, idx) == []
        assert cobol_references(doc, 12, 33, True, idx) == []

        # Duplicate symbol disambiguation:
        # 1. On REC-B's AMT declaration (line 7) -> PIC X(10)
        hover_b_decl = cobol_hover(doc, 7, 14, idx)
        assert hover_b_decl is not None
        assert "X(10)" in hover_b_decl["contents"]["value"]
        # 2. On AMT OF REC-B (line 14) -> PIC X(10)
        hover_b_qual = cobol_hover(doc, 14, 28, idx)
        assert hover_b_qual is not None
        assert "X(10)" in hover_b_qual["contents"]["value"]
        # 3. On REC-A's AMT declaration (line 5) -> PIC 9(3)
        hover_a_decl = cobol_hover(doc, 5, 14, idx)
        assert hover_a_decl is not None
        assert "9(3)" in hover_a_decl["contents"]["value"]

        # Same-line references: ADD WS-X TO WS-X (line 13) returns BOTH refs on line 13!
        refs = cobol_references(doc, 13, 16, True, idx)
        line13_refs = [r for r in refs if r["range"]["start"]["line"] == 13]
        assert len(line13_refs) == 2
        assert (
            line13_refs[0]["range"]["start"]["character"]
            != line13_refs[1]["range"]["start"]["character"]
        )

        # CodeLens and completions on valid program
        assert cobol_code_lenses(doc, idx)
        comps = cobol_completions(doc, 13, 16, idx)
        assert any(c["label"] == "WS-X" for c in comps)
        assert cobol_document_symbols(doc, idx)

    def test_jcl_conditional_block_parm_quoting_and_comments(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "PAYCALC.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. PAYCALC.\n       PROCEDURE DIVISION.\n       STOP RUN.\n",
            encoding="utf-8",
        )
        (tmp_path / "MYPROC.proc").write_text(
            "//MYPROC PROC\n//S1 EXEC PGM=IEFBR14\n// PEND\n",
            encoding="utf-8",
        )
        jcl_text = (
            "//CONDJOB JOB (ACCT),CLASS=A\n"
            "//*       EXEC PGM=PAYCALC\n"
            "//STEP1   EXEC MYPROC,PARM='PGM=PAYCALC'\n"
            "//IF1     IF (RC = 0) THEN\n"
            "//STEP2   EXEC PGM=PAYCALC\n"
            "//OUTDD   DD DSN=PROD.OUT.FILE,DISP=(NEW,CATLG)\n"
            "//        ELSE\n"
            "//STEP3   EXEC PGM=IEFBR14\n"
            "//        ENDIF\n"
        )
        idx = WorkspaceIndex(tmp_path)
        doc = _make_doc(jcl_text, path=tmp_path / "COND.jcl", language=LANG_JCL)

        # Comment line must not resolve or hover
        assert other_hover(doc, 1, 20, idx) is None
        assert other_definition(doc, 1, 20, idx) == []

        # EXEC MYPROC,PARM='PGM=PAYCALC': MYPROC resolves to proc, quoted PGM=PAYCALC does NOT resolve to program
        proc_defs = other_definition(doc, 2, 17, idx)
        assert len(proc_defs) == 1
        assert proc_defs[0]["uri"] == path_to_uri(tmp_path / "MYPROC.proc")
        assert other_definition(doc, 2, 35, idx) == []
        assert other_hover(doc, 2, 35, idx) is None

        # ConditionalBlock produces nested IF container with STEP2 & STEP3 (no bogus "(step)")
        syms = other_document_symbols(doc)
        job_children = syms[0]["children"]
        if_nodes = [c for c in job_children if c["name"].startswith("IF")]
        assert len(if_nodes) == 1
        nested_names = [c["name"] for c in if_nodes[0]["children"]]
        assert "STEP2" in nested_names
        assert "STEP3" in nested_names
        assert "(step)" not in nested_names

        # Hover on DD inside IF/THEN block works!
        dd_hover = other_hover(doc, 5, 4, idx)
        assert dd_hover is not None
        assert "PROD.OUT.FILE" in dd_hover["contents"]["value"]

    def test_pl1_and_hlasm_comments_and_entry_symbols(self, tmp_path: Path) -> None:
        (tmp_path / "SUBP.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. SUBP.\n       PROCEDURE DIVISION.\n       STOP RUN.\n",
            encoding="utf-8",
        )
        idx = WorkspaceIndex(tmp_path)

        # PL/I comment & string literal guards
        pli_text = (
            "MAINP: PROC;\n"
            "  /* CALL SUBP; %INCLUDE SUBP; */\n"
            "  X = 'CALL SUBP';\n"
            "END MAINP;\n"
        )
        pli_doc = _make_doc(pli_text, path=tmp_path / "M.pli", language=LANG_PL1)
        assert other_definition(pli_doc, 1, 11, idx) == []
        assert other_definition(pli_doc, 2, 13, idx) == []
        assert other_hover(pli_doc, 0, 0, idx) is None

        # HLASM comment guard and ENTRY operand symbol names
        asm_text = (
            "*        CALL SUBP\n"
            "MYPROG   CSECT\n"
            "         ENTRY ENT1,ENT2\n"
            "         END\n"
        )
        asm_doc = _make_doc(asm_text, path=tmp_path / "M.asm", language=LANG_HLASM)
        assert other_definition(asm_doc, 0, 15, idx) == []
        asm_syms = other_document_symbols(asm_doc)
        sym_names = [s["name"] for s in asm_syms]
        assert "MYPROG" in sym_names
        assert "ENT1" in sym_names
        assert "ENT2" in sym_names
        assert "ENTRY" not in sym_names

        # Unknown language returns empty
        unk_doc = _make_doc("hello", path=tmp_path / "README.md", language=LANG_UNKNOWN)
        assert other_diagnostics(unk_doc) == []
        assert other_document_symbols(unk_doc) == []
        assert other_definition(unk_doc, 0, 1, idx) == []


class TestAdditionalBranchCoverage:
    def test_cobol_copybook_defs_refs_hover_occurs_redefines_and_sections(
        self, tmp_path: Path
    ) -> None:
        cpy = tmp_path / "CUST.cpy"
        cpy.write_text(
            "      * cobol-lint: disable-next-line unused-variables\n"
            "       01 CUST-UNUSED PIC X.\n"
            "       01 CUST-REC.\n"
            "          05 CUST-ID PIC 9(6).\n",
            encoding="utf-8",
        )
        src = (
            "       IDENTIFICATION DIVISION.\n"
            "       PROGRAM-ID. RICH1.\n"
            "       DATA DIVISION.\n"
            "       WORKING-STORAGE SECTION.\n"
            "       COPY CUST.\n"
            "       COPY MISSINGCPY.\n"
            "       01 WS-TBL.\n"
            "          05 WS-ITEM PIC X(4) OCCURS 5 TIMES.\n"
            "          05 WS-RAW  PIC X(20).\n"
            "          05 WS-ALT REDEFINES WS-RAW PIC 9(20).\n"
            "       01 WS-ZERO PIC X.\n"
            "       PROCEDURE DIVISION.\n"
            "       MAIN-SEC SECTION.\n"
            "       MAIN-PARA.\n"
            "           DISPLAY 'IT''S' CUST-ID\n"
            "           CALL 'MISSINGPGM'\n"
            "           CALL 'SUBPROG'\n"
            "           IF WS-ZERO = '1'\n"
            "              DISPLAY WS-ITEM(1)\n"
            "           END-IF\n"
            "           STOP RUN.\n"
        )
        (tmp_path / "SUBPROG.cbl").write_text(
            "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. SUBPROG.\n       PROCEDURE DIVISION.\n       GOBACK.\n",
            encoding="utf-8",
        )
        p = tmp_path / "RICH1.cbl"
        p.write_text(src, encoding="utf-8")
        idx = WorkspaceIndex(tmp_path)
        doc = _make_doc(src, path=p)

        # Diagnostics exercise copybook suppression reader + external column offsets
        diags = cobol_diagnostics(doc, idx)
        assert isinstance(diags, list)

        # Symbols include PROCEDURE DIVISION -> MAIN-SEC SECTION -> MAIN-PARA
        syms = cobol_document_symbols(doc, idx)
        proc_div = [s for s in syms if s["name"] == "PROCEDURE DIVISION"][0]
        assert any(c["name"] == "MAIN-SEC SECTION" for c in proc_div["children"])

        # Hover on unresolved copybook, unresolved CALL, resolved CALL, OCCURS, REDEFINES, 0-ref item
        h_miss_cpy = cobol_hover(doc, 5, 14, idx)
        assert h_miss_cpy is not None and "not found" in h_miss_cpy["contents"]["value"]
        h_miss_call = cobol_hover(doc, 15, 20, idx)
        assert (
            h_miss_call is not None
            and "External Program" in h_miss_call["contents"]["value"]
        )
        h_sub_call = cobol_hover(doc, 16, 20, idx)
        assert h_sub_call is not None and "File:" in h_sub_call["contents"]["value"]
        h_occ = cobol_hover(doc, 7, 15, idx)
        assert h_occ is not None and "OCCURS" in h_occ["contents"]["value"]
        h_redef = cobol_hover(doc, 9, 15, idx)
        assert h_redef is not None and "REDEFINES" in h_redef["contents"]["value"]
        h_zero = cobol_hover(doc, 9, 30, idx)
        assert h_zero is not None and "References:" in h_zero["contents"]["value"]

        # Definition & references on CUST-ID jump into external copybook file CUST.cpy!
        cust_defs = cobol_definition(doc, 14, 29, idx)
        assert len(cust_defs) == 1
        assert cust_defs[0]["uri"] == path_to_uri(cpy)
        cust_refs = cobol_references(doc, 14, 29, True, idx)
        assert any(r["uri"] == path_to_uri(cpy) for r in cust_refs)

        # Completions on blank/whitespace position (empty prefix)
        all_comps = cobol_completions(doc, 14, 0, idx)
        assert any(c["label"] == "MOVE" for c in all_comps)
        assert any(c["label"] == "WS-ITEM" for c in all_comps)

        # CodeLens with cyclomatic complexity > 1
        lenses = cobol_code_lenses(doc, idx)
        assert any("complexity" in lens["command"]["title"] for lens in lenses)

    def test_cobol_analyzer_exception_and_free_format_fallbacks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        free_src = (
            "IDENTIFICATION DIVISION.\n"
            "PROGRAM-ID. FREE1.\n"
            "DATA DIVISION.\n"
            "WORKING-STORAGE SECTION.\n"
            "01 WS-F PIC 9(3).\n"
            "PROCEDURE DIVISION.\n"
            "MAIN-PARA.\n"
            "    MOVE 1 TO WS-F *> inline\n"
            "    STOP RUN.\n"
        )
        p = tmp_path / "FREE1.cbl"
        p.write_text(free_src, encoding="utf-8")
        idx = WorkspaceIndex(tmp_path)
        doc = _make_doc(free_src, path=p)

        # Inline comment at end of free-format line is ignored by hover
        assert cobol_hover(doc, 7, 25, idx) is None
        # Identifier before *> works
        h = cobol_hover(doc, 7, 15, idx)
        assert h is not None and "WS-F" in h["contents"]["value"]
        # Free-format rename works
        edit, err = cobol_rename(doc, 7, 15, "WS-G", idx)
        assert err is None and edit is not None

        # Analyzer exception fallbacks (XrefAnalyzer, compute_program_data_items, ComplexityAnalyzer)
        doc2 = _make_doc(free_src, path=p)
        monkeypatch.setattr(
            cobol_api.XrefAnalyzer,
            "analyze",
            lambda _self, _ast: (_ for _ in ()).throw(RuntimeError("xref boom")),
        )
        assert cobol_hover(doc2, 7, 15, idx) is None
        assert cobol_definition(doc2, 7, 15, idx) == []
        assert cobol_references(doc2, 7, 15, True, idx) == []
        assert cobol_code_lenses(doc2, idx) == []
        assert cobol_prepare_rename(doc2, 7, 15, idx) is None

        # Wrapped copybook parse error subtracts WRAPPER_HEAD_LINES and adds +7 fixed shift
        from lucille.core.errors import ParseError as CoreParseError

        bad_cpy = "       01 GOOD-REC.\n          05 BAD-FIELD PIC 9(5).\n"
        p_cpy = tmp_path / "BADSYN.cpy"
        p_cpy.write_text(bad_cpy, encoding="utf-8")
        cpy_doc = _make_doc(bad_cpy, path=p_cpy)
        cpy_bundle = analyze_cobol(cpy_doc, idx)
        assert cpy_bundle.wrapped is True
        cpy_bundle.parse_result.errors.append(
            CoreParseError(
                "Invalid data clause",
                line_number=cobol_api.WRAPPER_HEAD_LINES + 2,
                column=4,
            )
        )
        diags = cobol_diagnostics(cpy_doc, idx)
        assert len(diags) == 1
        assert diags[0]["code"] == "parse-error"
        assert diags[0]["range"]["start"] == {"line": 1, "character": 10}

        # ast is None fallback on document symbols / rename / formatting
        doc3 = _make_doc("", path=tmp_path / "EMPTY.cbl")
        bundle3 = analyze_cobol(doc3, idx)
        bundle3.ast = None
        assert cobol_document_symbols(doc3, idx) == []
        assert cobol_code_lenses(doc3, idx) == []
        assert cobol_prepare_rename(doc3, 0, 0, idx) is None
        assert cobol_rename(doc3, 0, 0, "X", idx)[0] is None
        assert cobol_formatting(doc3, idx) == []

    def test_workspace_index_and_other_languages_fallbacks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # WorkspaceIndex edge cases: nonexistent root, set_root, multiple candidates, limit, invalid changes
        idx = WorkspaceIndex(tmp_path / "does_not_exist")
        assert idx.search_symbols("") == []

        d1 = tmp_path / "a" / "sub"
        d2 = tmp_path / "b" / "sub"
        d1.mkdir(parents=True)
        d2.mkdir(parents=True)
        f1 = d1 / "SHARED.cbl"
        f2 = d2 / "SHARED.cbl"
        f1.write_text("", encoding="utf-8")
        f2.write_text("", encoding="utf-8")
        idx.set_root(tmp_path)
        assert idx.resolve_program("SHARED", d2 / "CALLER.cbl") == f2.resolve()
        assert len(idx.search_symbols("SHARED", limit=1)) == 1

        # Unregister one of two duplicate-stem files leaves the other intact
        f1.unlink()
        assert (
            idx.update_changes(
                [
                    "not-a-dict",
                    {"uri": 123},
                    {"uri": "untitled:1"},
                    {"uri": path_to_uri(f1), "type": 3},
                    {"uri": path_to_uri(tmp_path / "NEVER_INDEXED.cbl"), "type": 3},
                    {"uri": path_to_uri(f2), "type": 2},
                ]
            )
            is True
        )
        assert idx.resolve_program("SHARED") == f2.resolve()

        # Config load error handled gracefully
        monkeypatch.setattr(
            cobol_api,
            "load_project_config",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("bad toml")),
        )
        idx.refresh()
        assert idx.project_config is None

        # Other languages fallbacks: lint_job failure, JCL proc-only (no job name),
        # unresolved PGM hover, doubled quotes, PL/I ENTRY + double-quoted string, unnamed CSECT
        proc_only = _make_doc(
            "//MYPROC PROC\n//S1 EXEC PGM=UNKNOWNPGM,PARM='A''B'\n//DD1 DD DSN=A.B\n// PEND\n",
            path=tmp_path / "P.proc",
            language=LANG_JCL,
        )
        h_unk = other_hover(proc_only, 1, 16, idx)
        assert h_unk is not None and "UNKNOWNPGM" in h_unk["contents"]["value"]
        assert other_hover(proc_only, 0, 0, idx) is None
        assert other_definition(proc_only, 1, 16, idx) == []
        assert other_definition(proc_only, 99, 0, idx) == []

        monkeypatch.setattr(
            jcl_api,
            "lint_job",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("lint_job boom")),
        )
        jcl_ok = _make_doc(
            "//J1 JOB (A),CLASS=A\n//S1 EXEC PGM=IEFBR14\n//DD1 DD DSN=A.B\n",
            path=tmp_path / "OK.jcl",
            language=LANG_JCL,
        )
        assert other_diagnostics(jcl_ok) == []
        h_dd_nodisp = other_hover(jcl_ok, 2, 3, idx)
        assert h_dd_nodisp is not None and "A.B" in h_dd_nodisp["contents"]["value"]

        # PL/I ENTRY + %INCLUDE resolving to copybook + double-quoted string
        (tmp_path / "INCBOOK.cpy").write_text("       01 X PIC X.\n", encoding="utf-8")
        idx.refresh()
        pli_doc = _make_doc(
            'P1: PROC;\n  %INCLUDE INCBOOK;\n  X = "CALL SHARED";\nE1: ENTRY;\nEND P1;\n',
            path=tmp_path / "P1.pli",
            language=LANG_PL1,
        )
        assert other_definition(pli_doc, 1, 12, idx)[0]["uri"] == path_to_uri(
            tmp_path / "INCBOOK.cpy"
        )
        assert other_definition(pli_doc, 2, 13, idx) == []
        assert any(s["name"] == "P1" for s in other_document_symbols(pli_doc))

        # Unnamed CSECT + unresolved HLASM CALL
        asm_doc = _make_doc(
            "         CSECT\n         CALL NOSUCHPGM\n         END\n",
            path=tmp_path / "ANON.asm",
            language=LANG_HLASM,
        )
        assert any(s["name"] == "CSECT" for s in other_document_symbols(asm_doc))
        assert other_definition(asm_doc, 1, 16, idx) == []
