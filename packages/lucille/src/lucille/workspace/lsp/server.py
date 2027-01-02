"""Main Language Server Protocol (LSP) server loop for ``lu lsp``."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from lucille import __version__
from lucille.workspace.lsp.cobol_features import (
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
from lucille.workspace.lsp.documents import LANG_COBOL, DocumentStore, OpenDocument
from lucille.workspace.lsp.other_languages import (
    other_definition,
    other_diagnostics,
    other_document_symbols,
    other_hover,
)
from lucille.workspace.lsp.protocol import (
    ENC_UTF8,
    ENC_UTF16,
    ERR_INTERNAL,
    ERR_INVALID_REQUEST,
    ERR_METHOD_NOT_FOUND,
    ERR_REQUEST_FAILED,
    ERR_SERVER_NOT_INITIALIZED,
    LspFramingError,
    LspJsonError,
    make_error,
    make_notification,
    make_response,
    read_lsp_message,
    uri_to_path,
    write_lsp_message,
)
from lucille.workspace.lsp.workspace_index import WorkspaceIndex

logger = logging.getLogger(__name__)

_RequestHandler = Callable[[dict[str, Any]], Any]
_NotificationHandler = Callable[[dict[str, Any]], None]

_SERVER_CAPABILITIES: dict[str, Any] = {
    "textDocumentSync": {
        "openClose": True,
        "change": 1,  # Full document sync
        "save": {"includeText": True},
    },
    "hoverProvider": True,
    "definitionProvider": True,
    "referencesProvider": True,
    "documentSymbolProvider": True,
    "workspaceSymbolProvider": True,
    "codeLensProvider": {"resolveProvider": False},
    "completionProvider": {"triggerCharacters": ["-", " "]},
    "documentFormattingProvider": True,
    "renameProvider": {"prepareProvider": True},
}


class LspRequestError(RuntimeError):
    """Structured JSON-RPC error raised by a request handler."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LspServer:
    """Stdio Language Server Protocol server for COBOL, JCL, PL/I, and HLASM."""

    def __init__(
        self,
        input_stream: IO[bytes],
        output_stream: IO[bytes],
        *,
        root: Path | None = None,
    ) -> None:
        self._input = input_stream
        self._output = output_stream
        self._docs = DocumentStore()
        self._index = WorkspaceIndex(root)
        self._initialized = False
        self._shutdown_requested = False
        self._exit_code = 0
        self._done = False
        self._request_handlers: dict[str, _RequestHandler] = {
            "initialize": self._on_initialize,
            "shutdown": self._on_shutdown,
            "textDocument/documentSymbol": self._on_document_symbol,
            "textDocument/hover": self._on_hover,
            "textDocument/definition": self._on_definition,
            "textDocument/references": self._on_references,
            "textDocument/codeLens": self._on_code_lens,
            "textDocument/completion": self._on_completion,
            "textDocument/formatting": self._on_formatting,
            "textDocument/prepareRename": self._on_prepare_rename,
            "textDocument/rename": self._on_rename,
            "workspace/symbol": self._on_workspace_symbol,
        }
        self._notification_handlers: dict[str, _NotificationHandler] = {
            "initialized": self._on_initialized,
            "exit": self._on_exit,
            "textDocument/didOpen": self._on_did_open,
            "textDocument/didChange": self._on_did_change,
            "textDocument/didSave": self._on_did_save,
            "textDocument/didClose": self._on_did_close,
            "workspace/didChangeWatchedFiles": self._on_watched_files_changed,
            "workspace/didChangeConfiguration": self._on_config_changed,
            "$/cancelRequest": self._on_noop,
            "$/setTrace": self._on_noop,
        }

    def run(self) -> int:
        """Read and dispatch LSP messages until ``exit`` or stream EOF."""
        while not self._done:
            try:
                message = read_lsp_message(self._input)
            except LspJsonError as exc:
                logger.warning("LSP JSON error: %s", exc)
                self._send(make_error(None, exc.code, exc.message))
                continue
            except LspFramingError as exc:
                logger.warning("LSP framing error: %s", exc)
                self._exit_code = 1
                break
            if message is None:
                break
            self._handle_message(message)
        return self._exit_code

    def _handle_message(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str) or not method:
            if "id" in message:
                self._send(
                    make_error(
                        message["id"],
                        ERR_INVALID_REQUEST,
                        "Invalid Request: missing or non-string method",
                    )
                )
            return
        params = message.get("params")
        param_dict: dict[str, Any] = params if isinstance(params, dict) else {}
        if "id" in message:
            self._dispatch_request(message["id"], method, param_dict)
        else:
            self._dispatch_notification(method, param_dict)

    def _check_request_lifecycle(self, method: str) -> tuple[int, str] | None:
        if self._shutdown_requested:
            return ERR_INVALID_REQUEST, "Server is shutting down"
        if not self._initialized and method != "initialize":
            return ERR_SERVER_NOT_INITIALIZED, "Server not initialized"
        if self._initialized and method == "initialize":
            return ERR_INVALID_REQUEST, "Server already initialized"
        return None

    def _dispatch_request(
        self,
        request_id: int | str | None,
        method: str,
        params: dict[str, Any],
    ) -> None:
        lifecycle_err = self._check_request_lifecycle(method)
        if lifecycle_err is not None:
            self._send(make_error(request_id, lifecycle_err[0], lifecycle_err[1]))
            return
        handler = self._request_handlers.get(method)
        if handler is None:
            self._send(
                make_error(
                    request_id, ERR_METHOD_NOT_FOUND, f"Method not found: {method}"
                )
            )
            return
        try:
            result = handler(params)
        except LspRequestError as exc:
            self._send(make_error(request_id, exc.code, exc.message))
        except Exception as exc:
            logger.debug(
                "Unhandled LSP request error in %s: %s", method, exc, exc_info=True
            )
            self._send(
                make_error(
                    request_id, ERR_INTERNAL, f"Internal error in {method}: {exc}"
                )
            )
        else:
            self._send(make_response(request_id, result))

    def _dispatch_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "exit" and (not self._initialized or self._shutdown_requested):
            return
        handler = self._notification_handlers.get(method)
        if handler is None:
            return
        try:
            handler(params)
        except Exception as exc:
            logger.debug(
                "Unhandled LSP notification error in %s: %s", method, exc, exc_info=True
            )

    def _send(self, message: dict[str, Any]) -> None:
        write_lsp_message(self._output, message)

    def _publish_diagnostics(self, doc: OpenDocument) -> None:
        if doc.language == LANG_COBOL:
            diagnostics = cobol_diagnostics(doc, self._index)
        else:
            diagnostics = other_diagnostics(doc)
        self._send(
            make_notification(
                "textDocument/publishDiagnostics",
                {
                    "uri": doc.uri,
                    "version": doc.version,
                    "diagnostics": diagnostics,
                },
            )
        )

    def _clear_diagnostics(self, uri: str) -> None:
        self._send(
            make_notification(
                "textDocument/publishDiagnostics",
                {"uri": uri, "diagnostics": []},
            )
        )

    def _republish_all_diagnostics(self) -> None:
        for doc in self._docs.all_documents():
            doc.cache.clear()
            self._publish_diagnostics(doc)

    # ------------------------------------------------------------------
    # Lifecycle handlers
    # ------------------------------------------------------------------

    def _on_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        self._initialized = True
        encoding = _negotiate_position_encoding(params)
        self._docs.set_position_encoding(encoding)
        roots = _extract_root_paths(params)
        if roots and not self._index.roots:
            self._index.set_roots(roots)
        capabilities = {**_SERVER_CAPABILITIES, "positionEncoding": encoding}
        return {
            "capabilities": capabilities,
            "serverInfo": {
                "name": "lucille-lsp",
                "version": __version__,
            },
        }

    def _on_initialized(self, _params: dict[str, Any]) -> None:
        logger.debug("lucille-lsp initialized (roots=%s)", self._index.roots)

    def _on_shutdown(self, _params: dict[str, Any]) -> None:
        self._shutdown_requested = True
        return None

    def _on_exit(self, _params: dict[str, Any]) -> None:
        self._exit_code = 0 if self._shutdown_requested else 1
        self._done = True

    def _on_noop(self, _params: dict[str, Any]) -> None:
        return None

    # ------------------------------------------------------------------
    # Document sync handlers
    # ------------------------------------------------------------------

    def _on_did_open(self, params: dict[str, Any]) -> None:
        td = params.get("textDocument", {})
        uri = str(td.get("uri", ""))
        if not uri:
            return
        doc = self._docs.open(
            uri=uri,
            language_id=str(td.get("languageId", "")),
            version=int(td.get("version", 0)),
            text=str(td.get("text", "")),
        )
        self._publish_diagnostics(doc)

    def _on_did_change(self, params: dict[str, Any]) -> None:
        td = params.get("textDocument", {})
        uri = str(td.get("uri", ""))
        changes = params.get("contentChanges", [])
        if not uri or not isinstance(changes, list):
            return
        doc = self._docs.change(uri, int(td.get("version", 0)), changes)
        if doc is not None:
            self._publish_diagnostics(doc)

    def _on_did_save(self, params: dict[str, Any]) -> None:
        td = params.get("textDocument", {})
        uri = str(td.get("uri", ""))
        doc = self._docs.get(uri)
        if doc is None:
            return
        if "text" in params and isinstance(params["text"], str):
            doc.update(params["text"], doc.version)
        self._publish_diagnostics(doc)

    def _on_did_close(self, params: dict[str, Any]) -> None:
        td = params.get("textDocument", {})
        uri = str(td.get("uri", ""))
        if not uri:
            return
        self._docs.close(uri)
        self._clear_diagnostics(uri)

    def _on_watched_files_changed(self, params: dict[str, Any]) -> None:
        changes = params.get("changes", [])
        if not isinstance(changes, list) or not changes:
            return
        if self._index.update_changes(changes):
            self._republish_all_diagnostics()

    def _on_config_changed(self, _params: dict[str, Any]) -> None:
        self._index.refresh()
        self._republish_all_diagnostics()

    # ------------------------------------------------------------------
    # Language feature request handlers
    # ------------------------------------------------------------------

    def _doc_from_params(self, params: dict[str, Any]) -> OpenDocument | None:
        td = params.get("textDocument", {})
        uri = str(td.get("uri", ""))
        return self._docs.get(uri)

    def _on_document_symbol(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        if doc is None:
            return []
        if doc.language == LANG_COBOL:
            return cobol_document_symbols(doc, self._index)
        return other_document_symbols(doc)

    def _on_hover(self, params: dict[str, Any]) -> dict[str, Any] | None:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        if doc is None or not isinstance(pos, dict):
            return None
        line = int(pos.get("line", 0))
        character = int(pos.get("character", 0))
        if doc.language == LANG_COBOL:
            return cobol_hover(doc, line, character, self._index)
        return other_hover(doc, line, character, self._index)

    def _on_definition(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        if doc is None or not isinstance(pos, dict):
            return []
        line = int(pos.get("line", 0))
        character = int(pos.get("character", 0))
        if doc.language == LANG_COBOL:
            return cobol_definition(doc, line, character, self._index)
        return other_definition(doc, line, character, self._index)

    def _on_references(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        if doc is None or not isinstance(pos, dict) or doc.language != LANG_COBOL:
            return []
        ctx = params.get("context", {})
        include_decl = (
            bool(ctx.get("includeDeclaration", True)) if isinstance(ctx, dict) else True
        )
        return cobol_references(
            doc,
            int(pos.get("line", 0)),
            int(pos.get("character", 0)),
            include_decl,
            self._index,
        )

    def _on_code_lens(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        if doc is None or doc.language != LANG_COBOL:
            return []
        return cobol_code_lenses(doc, self._index)

    def _on_completion(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        if doc is None or not isinstance(pos, dict) or doc.language != LANG_COBOL:
            return []
        return cobol_completions(
            doc,
            int(pos.get("line", 0)),
            int(pos.get("character", 0)),
            self._index,
        )

    def _on_formatting(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        doc = self._doc_from_params(params)
        if doc is None or doc.language != LANG_COBOL:
            return []
        return cobol_formatting(doc, self._index)

    def _on_prepare_rename(self, params: dict[str, Any]) -> dict[str, Any] | None:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        if doc is None or not isinstance(pos, dict) or doc.language != LANG_COBOL:
            return None
        return cobol_prepare_rename(
            doc,
            int(pos.get("line", 0)),
            int(pos.get("character", 0)),
            self._index,
        )

    def _on_rename(self, params: dict[str, Any]) -> dict[str, Any] | None:
        doc = self._doc_from_params(params)
        pos = params.get("position", {})
        new_name = str(params.get("newName", ""))
        if doc is None or not isinstance(pos, dict) or doc.language != LANG_COBOL:
            return None
        edit, error = cobol_rename(
            doc,
            int(pos.get("line", 0)),
            int(pos.get("character", 0)),
            new_name,
            self._index,
        )
        if error is not None:
            raise LspRequestError(ERR_REQUEST_FAILED, error)
        return edit

    def _on_workspace_symbol(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        query = str(params.get("query", ""))
        return self._index.search_symbols(query)


def _negotiate_position_encoding(params: dict[str, Any]) -> str:
    caps = params.get("capabilities")
    if not isinstance(caps, dict):
        return ENC_UTF16
    general = caps.get("general")
    if not isinstance(general, dict):
        return ENC_UTF16
    encodings = general.get("positionEncodings")
    if isinstance(encodings, list) and ENC_UTF8 in encodings:
        return ENC_UTF8
    return ENC_UTF16


def _extract_root_paths(params: dict[str, Any]) -> list[Path]:
    roots: list[Path] = []
    folders = params.get("workspaceFolders")
    if isinstance(folders, list):
        for folder in folders:
            if isinstance(folder, dict) and isinstance(folder.get("uri"), str):
                path = uri_to_path(folder["uri"])
                if path is not None:
                    roots.append(path)
    if roots:
        return roots
    root_uri = params.get("rootUri")
    if isinstance(root_uri, str):
        path = uri_to_path(root_uri)
        if path is not None:
            return [path]
    root_path = params.get("rootPath")
    if isinstance(root_path, str) and root_path:
        return [Path(root_path)]
    return []
