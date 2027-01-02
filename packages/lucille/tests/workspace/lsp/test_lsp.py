"""Unit and integration tests for ``lucille.workspace.lsp`` (``lu lsp``)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.lsp.cli import main as lsp_cli_main
from lucille.workspace.lsp.documents import (
    LANG_COBOL,
    LANG_HLASM,
    LANG_JCL,
    LANG_PL1,
    LANG_UNKNOWN,
    DocumentStore,
    detect_language,
)
from lucille.workspace.lsp.protocol import (
    ERR_METHOD_NOT_FOUND,
    ERR_REQUEST_FAILED,
    LspFramingError,
    path_to_uri,
    read_lsp_message,
    uri_to_path,
    write_lsp_message,
)
from lucille.workspace.lsp.server import LspServer
from lucille.workspace.lsp.workspace_index import WorkspaceIndex

SAMPLE_COBOL = (
    "       IDENTIFICATION DIVISION.\n"
    "       PROGRAM-ID. PAYCALC.\n"
    "       DATA DIVISION.\n"
    "       WORKING-STORAGE SECTION.\n"
    "       COPY CUSTCOPY.\n"
    "       01 WS-RECORD.\n"
    "          05 WS-AMOUNT       PIC 9(5)V99 COMP-3.\n"
    "          05 WS-STATUS       PIC X(1).\n"
    "             88 WS-OK        VALUE 'Y'.\n"
    "       PROCEDURE DIVISION.\n"
    "       MAIN-PARA.\n"
    "           MOVE 100 TO WS-AMOUNT\n"
    "           IF WS-OK\n"
    "              PERFORM CALC-TAX\n"
    "           END-IF\n"
    "           CALL 'SUBPROG'\n"
    "           STOP RUN.\n"
    "       CALC-TAX.\n"
    "           ADD 1 TO WS-AMOUNT.\n"
)

SAMPLE_COPYBOOK = (
    "       01 CUST-REC.\n"
    "          05 CUST-ID   PIC 9(6).\n"
    "          05 CUST-NAME PIC X(30).\n"
)

SAMPLE_JCL = (
    "//PAYJOB  JOB (ACCT),'PAYROLL',CLASS=A\n"
    "//STEP1   EXEC PGM=PAYCALC\n"
    "//INFILE  DD DSN=PROD.CUST.MASTER,DISP=SHR\n"
    "//STEP2   EXEC MYPROC\n"
)

SAMPLE_PL1 = (
    "PAYDRV: PROC OPTIONS(MAIN);\n  %INCLUDE PAYINC;\n  CALL PAYCALC;\nEND PAYDRV;\n"
)

SAMPLE_ASM = "DATERTN  CSECT\nWORKAREA DSECT\n         CALL PAYCALC\n         END\n"


def _frame_messages(messages: list[dict[str, Any]]) -> bytes:
    buf = io.BytesIO()
    for msg in messages:
        write_lsp_message(buf, msg)
    return buf.getvalue()


def _read_all_messages(raw: bytes) -> list[dict[str, Any]]:
    stream = io.BytesIO(raw)
    out: list[dict[str, Any]] = []
    while True:
        msg = read_lsp_message(stream)
        if msg is None:
            break
        out.append(msg)
    return out


def _run_session(
    messages: list[dict[str, Any]],
    *,
    root: Path | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    inp = io.BytesIO(_frame_messages(messages))
    out = io.BytesIO()
    server = LspServer(inp, out, root=root)
    code = server.run()
    return code, _read_all_messages(out.getvalue())


def _setup_workspace(tmp_path: Path) -> dict[str, Path]:
    cpy_dir = tmp_path / "copybooks"
    cpy_dir.mkdir()
    copybook = cpy_dir / "CUSTCOPY.cpy"
    copybook.write_text(SAMPLE_COPYBOOK, encoding="utf-8")

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    prog = src_dir / "PAYCALC.cbl"
    prog.write_text(SAMPLE_COBOL, encoding="utf-8")
    sub = src_dir / "SUBPROG.cbl"
    sub.write_text(
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. SUBPROG.\n"
        "       PROCEDURE DIVISION.\n"
        "       GOBACK.\n",
        encoding="utf-8",
    )
    jcl = src_dir / "PAYJOB.jcl"
    jcl.write_text(SAMPLE_JCL, encoding="utf-8")
    proc = src_dir / "MYPROC.proc"
    proc.write_text("//MYPROC PROC\n//S1 EXEC PGM=IEFBR14\n// PEND\n", encoding="utf-8")
    pli = src_dir / "PAYDRV.pli"
    pli.write_text(SAMPLE_PL1, encoding="utf-8")
    inc = src_dir / "PAYINC.inc"
    inc.write_text("/* include */\n", encoding="utf-8")
    asm = src_dir / "DATERTN.asm"
    asm.write_text(SAMPLE_ASM, encoding="utf-8")
    (tmp_path / "lucille.toml").write_text(
        '[cobol.project]\ncopybook_path = ["copybooks"]\n',
        encoding="utf-8",
    )
    return {
        "copybook": copybook,
        "prog": prog,
        "sub": sub,
        "jcl": jcl,
        "proc": proc,
        "pli": pli,
        "inc": inc,
        "asm": asm,
    }


class TestProtocolAndDocuments:
    def test_framing_roundtrip_and_errors(self) -> None:
        buf = io.BytesIO()
        write_lsp_message(buf, {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
        buf.seek(0)
        assert read_lsp_message(buf) == {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"ok": True},
        }
        assert read_lsp_message(buf) is None

        with pytest.raises(LspFramingError, match="missing"):
            read_lsp_message(io.BytesIO(b"\r\n{}"))
        with pytest.raises(LspFramingError, match="malformed"):
            read_lsp_message(io.BytesIO(b"Content-Length: abc\r\n\r\n{}"))
        with pytest.raises(LspFramingError, match="non-positive"):
            read_lsp_message(io.BytesIO(b"Content-Length: 0\r\n\r\n"))
        with pytest.raises(LspFramingError, match="truncated"):
            read_lsp_message(io.BytesIO(b"Content-Length: 50\r\n\r\n{}"))
        with pytest.raises(LspFramingError, match="unparseable"):
            read_lsp_message(io.BytesIO(b"Content-Length: 3\r\n\r\n{{{"))
        with pytest.raises(LspFramingError, match="JSON object"):
            read_lsp_message(io.BytesIO(b"Content-Length: 2\r\n\r\n[]"))
        with pytest.raises(LspFramingError, match="non-ASCII"):
            read_lsp_message(io.BytesIO(b"\xff\xfe\r\n\r\n"))

    def test_uri_roundtrip_and_windows_path(self, tmp_path: Path) -> None:
        p = tmp_path / "my file.cbl"
        p.write_text("", encoding="utf-8")
        uri = path_to_uri(p)
        assert uri_to_path(uri) == p.resolve()
        assert uri_to_path("untitled:1") is None
        win = uri_to_path("file:///C:/repo/PROG.cbl")
        assert win == Path("C:/repo/PROG.cbl")

    def test_detect_language_and_document_store(self, tmp_path: Path) -> None:
        assert detect_language("cobol", None) == LANG_COBOL
        assert detect_language("jcl", None) == LANG_JCL
        assert detect_language("pl1", None) == LANG_PL1
        assert detect_language("hlasm", None) == LANG_HLASM
        assert detect_language("", tmp_path / "A.cbl") == LANG_COBOL
        assert detect_language("", tmp_path / "A.jcl") == LANG_JCL
        assert detect_language("", tmp_path / "A.pli") == LANG_PL1
        assert detect_language("", tmp_path / "A.asm") == LANG_HLASM
        assert detect_language("", tmp_path / "README.md") == LANG_UNKNOWN
        assert detect_language("", None) == LANG_UNKNOWN

        store = DocumentStore()
        uri = path_to_uri(tmp_path / "A.cbl")
        doc = store.open(uri, "cobol", 1, "LINE-ONE\nLINE-TWO\n")
        assert doc.word_at(0, 2) == ("LINE-ONE", 0, 8)
        assert doc.word_at(5, 0) is None

        # Incremental change
        doc = store.change(
            uri,
            2,
            [
                {
                    "range": {
                        "start": {"line": 0, "character": 5},
                        "end": {"line": 0, "character": 8},
                    },
                    "text": "111",
                }
            ],
        )
        assert doc is not None
        assert doc.lines[0] == "LINE-111"
        store.close(uri)
        assert store.get(uri) is None

    def test_workspace_index_resolves_members(self, tmp_path: Path) -> None:
        files = _setup_workspace(tmp_path)
        idx = WorkspaceIndex(tmp_path)
        assert (
            idx.resolve_copybook("CUSTCOPY", files["prog"])
            == files["copybook"].resolve()
        )
        assert idx.resolve_program("SUBPROG", files["prog"]) == files["sub"].resolve()
        assert idx.resolve_proc("MYPROC", files["jcl"]) == files["proc"].resolve()
        assert idx.resolve_copybook("") is None
        syms = idx.search_symbols("PAY")
        names = {s["name"] for s in syms}
        assert {"PAYCALC", "PAYJOB", "PAYDRV", "PAYINC"} <= names


class TestCobolLspFeatures:
    def test_full_cobol_lifecycle(self, tmp_path: Path) -> None:
        files = _setup_workspace(tmp_path)
        prog_uri = path_to_uri(files["prog"])

        code, replies = _run_session(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"workspaceFolders": [{"uri": path_to_uri(tmp_path)}]},
                },
                {"jsonrpc": "2.0", "method": "initialized", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": prog_uri,
                            "languageId": "cobol",
                            "version": 1,
                            "text": SAMPLE_COBOL,
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": prog_uri}},
                },
                # Hover on WS-AMOUNT (line 11: "           MOVE 100 TO WS-AMOUNT")
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                    },
                },
                # Hover on CALC-TAX paragraph (line 13)
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 13, "character": 24},
                    },
                },
                # Hover & Definition on COPY CUSTCOPY (line 4)
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 4, "character": 14},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 4, "character": 14},
                    },
                },
                # Definition on CALL 'SUBPROG' (line 15)
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 15, "character": 19},
                    },
                },
                # Definition on WS-AMOUNT (line 11 -> line 6)
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                    },
                },
                # References on WS-AMOUNT
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "textDocument/references",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                        "context": {"includeDeclaration": True},
                    },
                },
                # CodeLens
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "textDocument/codeLens",
                    "params": {"textDocument": {"uri": prog_uri}},
                },
                # Completion
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "textDocument/completion",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                    },
                },
                # PrepareRename & Rename WS-AMOUNT -> WS-TOTAL
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "textDocument/prepareRename",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 13,
                    "method": "textDocument/rename",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                        "newName": "WS-TOTAL",
                    },
                },
                # Invalid rename (reserved word)
                {
                    "jsonrpc": "2.0",
                    "id": 14,
                    "method": "textDocument/rename",
                    "params": {
                        "textDocument": {"uri": prog_uri},
                        "position": {"line": 11, "character": 25},
                        "newName": "MOVE",
                    },
                },
                # Document formatting
                {
                    "jsonrpc": "2.0",
                    "id": 15,
                    "method": "textDocument/formatting",
                    "params": {"textDocument": {"uri": prog_uri}, "options": {}},
                },
                # Workspace symbol
                {
                    "jsonrpc": "2.0",
                    "id": 16,
                    "method": "workspace/symbol",
                    "params": {"query": "SUBPROG"},
                },
                # Unknown method
                {"jsonrpc": "2.0", "id": 17, "method": "unknown/method", "params": {}},
                {"jsonrpc": "2.0", "id": 18, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )

        assert code == 0
        by_id = {m["id"]: m for m in replies if "id" in m}
        notifs = [m for m in replies if "id" not in m]

        assert by_id[1]["result"]["serverInfo"]["name"] == "lucille-lsp"
        assert any(n["method"] == "textDocument/publishDiagnostics" for n in notifs)

        symbols = by_id[2]["result"]
        div_names = [s["name"] for s in symbols]
        assert "IDENTIFICATION DIVISION" in div_names
        assert "DATA DIVISION" in div_names
        assert "PROCEDURE DIVISION" in div_names

        hover_var = by_id[3]["result"]["contents"]["value"]
        assert "WS-AMOUNT" in hover_var
        assert "9(5)V99" in hover_var
        assert "Offset" in hover_var

        hover_para = by_id[4]["result"]["contents"]["value"]
        assert "CALC-TAX" in hover_para
        assert "Complexity" in hover_para

        hover_copy = by_id[5]["result"]["contents"]["value"]
        assert "CUSTCOPY" in hover_copy

        copy_defs = by_id[6]["result"]
        assert len(copy_defs) == 1
        assert copy_defs[0]["uri"] == path_to_uri(files["copybook"])

        call_defs = by_id[7]["result"]
        assert len(call_defs) == 1
        assert call_defs[0]["uri"] == path_to_uri(files["sub"])

        var_defs = by_id[8]["result"]
        assert len(var_defs) == 1
        assert var_defs[0]["range"]["start"]["line"] == 6

        refs = by_id[9]["result"]
        assert len(refs) >= 3  # decl + MOVE + ADD

        lenses = by_id[10]["result"]
        assert any(
            "MAIN-PARA" in str(lens) or "reference" in lens["command"]["title"]
            for lens in lenses
        )

        comps = by_id[11]["result"]
        assert any(c["label"] == "WS-AMOUNT" for c in comps)

        assert by_id[12]["result"]["placeholder"] == "WS-AMOUNT"
        rename_edits = by_id[13]["result"]["changes"][prog_uri]
        assert len(rename_edits) >= 3
        assert all(e["newText"] == "WS-TOTAL" for e in rename_edits)

        assert by_id[14]["error"]["code"] == ERR_REQUEST_FAILED
        assert isinstance(by_id[15]["result"], list)
        assert any(s["name"] == "SUBPROG" for s in by_id[16]["result"])
        assert by_id[17]["error"]["code"] == ERR_METHOD_NOT_FOUND

    def test_copybook_fragment_and_did_change_and_close(self, tmp_path: Path) -> None:
        files = _setup_workspace(tmp_path)
        cpy_uri = path_to_uri(files["copybook"])
        code, replies = _run_session(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"rootUri": path_to_uri(tmp_path)},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": cpy_uri,
                            "languageId": "cobol",
                            "version": 1,
                            "text": SAMPLE_COPYBOOK,
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": cpy_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didChange",
                    "params": {
                        "textDocument": {"uri": cpy_uri, "version": 2},
                        "contentChanges": [
                            {
                                "text": SAMPLE_COPYBOOK
                                + "          05 CUST-ZIP PIC 9(5).\n"
                            }
                        ],
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didSave",
                    "params": {"textDocument": {"uri": cpy_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "workspace/didChangeWatchedFiles",
                    "params": {"changes": []},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didClose",
                    "params": {"textDocument": {"uri": cpy_uri}},
                },
                {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        assert code == 0
        by_id = {m["id"]: m for m in replies if "id" in m}
        assert len(by_id[2]["result"]) >= 1
        close_diag = [
            m
            for m in replies
            if m.get("method") == "textDocument/publishDiagnostics"
            and m["params"]["diagnostics"] == []
        ]
        assert close_diag


class TestOtherLanguagesLsp:
    def test_jcl_pl1_and_asm_features(self, tmp_path: Path) -> None:
        files = _setup_workspace(tmp_path)
        jcl_uri = path_to_uri(files["jcl"])
        pli_uri = path_to_uri(files["pli"])
        asm_uri = path_to_uri(files["asm"])

        code, replies = _run_session(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"rootPath": str(tmp_path)},
                },
                # Open JCL, PL/I, ASM
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": jcl_uri,
                            "languageId": "jcl",
                            "version": 1,
                            "text": SAMPLE_JCL,
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": pli_uri,
                            "languageId": "pl1",
                            "version": 1,
                            "text": SAMPLE_PL1,
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": asm_uri,
                            "languageId": "hlasm",
                            "version": 1,
                            "text": SAMPLE_ASM,
                        }
                    },
                },
                # Symbols for all 3
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": jcl_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": pli_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": asm_uri}},
                },
                # JCL hover & definition on PGM=PAYCALC (line 1) and DD (line 2) and PROC (line 3)
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": jcl_uri},
                        "position": {"line": 1, "character": 20},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": jcl_uri},
                        "position": {"line": 2, "character": 4},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": jcl_uri},
                        "position": {"line": 1, "character": 20},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": jcl_uri},
                        "position": {"line": 3, "character": 16},
                    },
                },
                # PL/I %INCLUDE & CALL definition
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": pli_uri},
                        "position": {"line": 1, "character": 12},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": pli_uri},
                        "position": {"line": 2, "character": 8},
                    },
                },
                # ASM CALL definition
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": asm_uri},
                        "position": {"line": 2, "character": 15},
                    },
                },
                {"jsonrpc": "2.0", "id": 12, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )

        assert code == 0
        by_id = {m["id"]: m for m in replies if "id" in m}

        assert by_id[2]["result"][0]["name"] == "PAYJOB"
        assert len(by_id[2]["result"][0]["children"]) == 2
        assert by_id[3]["result"][0]["name"] == "PAYDRV"
        assert any(s["name"] == "DATERTN" for s in by_id[4]["result"])

        assert "PAYCALC" in by_id[5]["result"]["contents"]["value"]
        assert "PROD.CUST.MASTER" in by_id[6]["result"]["contents"]["value"]
        assert by_id[7]["result"][0]["uri"] == path_to_uri(files["prog"])
        assert by_id[8]["result"][0]["uri"] == path_to_uri(files["proc"])
        assert by_id[9]["result"][0]["uri"] == path_to_uri(files["inc"])
        assert by_id[10]["result"][0]["uri"] == path_to_uri(files["prog"])
        assert by_id[11]["result"][0]["uri"] == path_to_uri(files["prog"])


class TestLspLifecycleAndCli:
    def test_exit_without_shutdown_returns_1(self) -> None:
        code, _ = _run_session([{"jsonrpc": "2.0", "method": "exit", "params": None}])
        assert code == 1

    def test_framing_error_stops_server_with_nonzero_exit(self) -> None:
        inp = io.BytesIO(b"Content-Length: nope\r\n\r\n")
        out = io.BytesIO()
        server = LspServer(inp, out)
        assert server.run() == 1

    def test_missing_documents_and_diagnostics_errors(self, tmp_path: Path) -> None:
        bad_cobol_uri = path_to_uri(tmp_path / "BAD.cbl")
        bad_jcl_uri = path_to_uri(tmp_path / "BAD.jcl")
        missing_uri = path_to_uri(tmp_path / "NOPE.cbl")
        code, replies = _run_session(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 99}},
                {
                    "jsonrpc": "2.0",
                    "method": "workspace/didChangeConfiguration",
                    "params": {},
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": bad_cobol_uri,
                            "languageId": "cobol",
                            "version": 1,
                            "text": (
                                "       IDENTIFICATION DIVISION.\n"
                                "       PROGRAM-ID. BADPGM.\n"
                                "       DATA DIVISION.\n"
                                "       WORKING-STORAGE SECTION.\n"
                                "       01 WS-UNUSED PIC X(5).\n"
                                "       PROCEDURE DIVISION.\n"
                                "       MAIN-PARA.\n"
                                "           STOP RUN.\n"
                                "       DEAD-PARA.\n"
                                "           DISPLAY 'NEVER'.\n"
                            ),
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": bad_jcl_uri,
                            "languageId": "jcl",
                            "version": 1,
                            "text": "//BADJOB JOB (ACCT),CLASS=A\n//STEP1 EXEC PGM=PROG\n//DD1 DD DSN=LITERAL.DS,DISP=SHR\n",
                        }
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/documentSymbol",
                    "params": {"textDocument": {"uri": missing_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "textDocument/definition",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "textDocument/references",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "textDocument/codeLens",
                    "params": {"textDocument": {"uri": missing_uri}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "textDocument/completion",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "textDocument/formatting",
                    "params": {"textDocument": {"uri": missing_uri}, "options": {}},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "textDocument/prepareRename",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "textDocument/rename",
                    "params": {
                        "textDocument": {"uri": missing_uri},
                        "position": {"line": 0, "character": 0},
                        "newName": "WS-X",
                    },
                },
                {"jsonrpc": "2.0", "id": 11, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        assert code == 0
        by_id = {m["id"]: m for m in replies if "id" in m}
        assert by_id[2]["result"] == []
        assert by_id[3]["result"] is None
        assert by_id[4]["result"] == []
        assert by_id[5]["result"] == []
        assert by_id[6]["result"] == []
        assert by_id[7]["result"] == []
        assert by_id[8]["result"] == []
        assert by_id[9]["result"] is None
        assert by_id[10]["result"] is None
        diag_notifs = [
            m for m in replies if m.get("method") == "textDocument/publishDiagnostics"
        ]
        assert any(
            n["params"]["uri"] == bad_cobol_uri and len(n["params"]["diagnostics"]) >= 1
            for n in diag_notifs
        )
        assert any(
            n["params"]["uri"] == bad_jcl_uri and len(n["params"]["diagnostics"]) >= 1
            for n in diag_notifs
        )

    def test_cli_help_and_log_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        assert lsp_cli_main(["--help"]) == 0
        assert "usage: lu lsp" in capsys.readouterr().out

        log_path = tmp_path / "lsp.log"
        payload = _frame_messages(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None},
                {"jsonrpc": "2.0", "method": "exit", "params": None},
            ]
        )
        fake_in = io.TextIOWrapper(io.BytesIO(payload))
        fake_out = io.TextIOWrapper(io.BytesIO())
        monkeypatch.setattr("sys.stdin", fake_in)
        monkeypatch.setattr("sys.stdout", fake_out)
        assert (
            lsp_cli_main(
                ["--root", str(tmp_path), "--log-file", str(log_path), "--verbose"]
            )
            == 0
        )
        assert log_path.exists()
