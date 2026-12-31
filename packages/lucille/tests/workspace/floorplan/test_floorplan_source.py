"""Tests for floorplan source viewer backend (``source.py`` and ``GET /api/source``)."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lucille.workspace.floorplan import serve, source
from lucille.workspace.floorplan.cli import main


@pytest.fixture
def built(repo: Path) -> Path:
    assert main(["build", str(repo), "--no-progress"]) == 0
    return repo / ".lucille" / "floorplan"


@pytest.fixture
def live_server(repo: Path, built: Path) -> Iterator[serve.MapServer]:
    state = serve.MapServer(repo, built, cli=None, code_viewer=True)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield state
    http.stopping.set()
    http.shutdown()
    http.server_close()


def _get(
    state: serve.MapServer,
    url_path: str,
    *,
    token: str | None | bool = None,
    host: str | None = None,
    origin: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any] | str, dict[str, str]]:
    headers: dict[str, str] = {}
    if token is not False:
        headers["X-Floorplan-Token"] = token if isinstance(token, str) else state.token
    if host is not None:
        headers["Host"] = host
    if origin is not None:
        headers["Origin"] = origin
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        f"http://127.0.0.1:{state.port}{url_path}",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            body = res.read().decode("utf-8")
            ct = res.headers.get("Content-Type", "")
            hdrs = {k.lower(): v for k, v in res.headers.items()}
            return res.status, (json.loads(body) if "json" in ct else body), hdrs
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        try:
            parsed: dict[str, Any] | str = json.loads(body) if body else ""
        except ValueError:
            parsed = body
        return exc.code, parsed, hdrs


# ---- Live settings vs static HTML ----


def test_server_settings_exposes_source_flag_and_static_omits_it(
    repo: Path,
    live_server: serve.MapServer,
    built: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert live_server.settings()["codeViewer"] is True
    assert live_server.settings()["source"] is True
    status, page, _ = _get(live_server, "/")
    assert status == 200
    assert isinstance(page, str)
    assert "window.FLOORPLAN_SERVER=" in page
    assert '"codeViewer":true' in page
    assert '"source":true' in page
    static_html = (built / "index.html").read_text("utf-8")
    assert "window.FLOORPLAN_SERVER=" not in static_html
    assert 'window.FLOORPLAN_FEATURES={"codeViewer":false};' in static_html

    # Default MapServer (without code_viewer=True) disables /api/source*
    monkeypatch.delenv("LUCILLE_FLOORPLAN_CODE_VIEWER", raising=False)
    default_state = serve.MapServer(repo, built, cli=None)
    assert default_state.code_viewer is False
    assert default_state.settings()["codeViewer"] is False
    assert default_state.settings()["source"] is False
    http = serve.start(default_state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        st_off, data_off, _ = _get(default_state, "/api/source?path=cbl/ORDMAIN.cbl")
        assert st_off == 404
        assert isinstance(data_off, dict) and data_off["code"] == "disabled"
        st_s, data_s, _ = _get(
            default_state, "/api/source/search?path=cbl/ORDMAIN.cbl&q=ORD"
        )
        assert st_s == 404
        assert isinstance(data_s, dict) and data_s["code"] == "disabled"
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


# ---- Happy path & metadata ----


def test_get_source_cobol_and_prefix_normalization(
    live_server: serve.MapServer,
) -> None:
    for raw in (
        "cbl/ORDMAIN.cbl",
        "f:cbl/ORDMAIN.cbl",
        "./cbl/ORDMAIN.cbl",
        "cbl\\ORDMAIN.cbl",
    ):
        qs = urllib.parse.urlencode({"path": raw})
        status, data, hdrs = _get(live_server, f"/api/source?{qs}")
        assert status == 200
        assert hdrs.get("cache-control") == "no-store"
        assert isinstance(data, dict)
        assert data["path"] == "cbl/ORDMAIN.cbl"
        assert data["name"] == "ORDMAIN"
        assert data["language"] == "COBOL"
        assert data["kind"] == "program"
        assert data["encoding"] == "utf-8"
        assert data["inMap"] is True
        assert data["startLine"] == 1
        assert data["endLine"] == data["totalLines"]
        assert data["truncated"] is False
        assert data["hasMore"] is False
        assert "IDENTIFICATION DIVISION." in data["lines"][0]
        names = [o["name"] for o in data["outline"]]
        assert "IDENTIFICATION DIVISION" in names
        assert "DATA DIVISION" in names
        assert "PROCEDURE DIVISION" in names
        assert "WS-X" in names


def test_get_source_outline_opt_out_and_not_in_map(
    repo: Path, live_server: serve.MapServer
) -> None:
    extra = repo / "notes.txt"
    extra.write_text("line one\nline two\n", encoding="utf-8")
    qs = urllib.parse.urlencode({"path": "notes.txt", "outline": "0"})
    status, data, _ = _get(live_server, f"/api/source?{qs}")
    assert status == 200
    assert isinstance(data, dict)
    assert data["inMap"] is False
    assert data["language"] == "text"
    assert data["outline"] == []
    assert data["lines"] == ["line one", "line two"]


def test_get_source_empty_file(repo: Path, live_server: serve.MapServer) -> None:
    (repo / "cbl" / "EMPTY.cbl").write_text("", encoding="utf-8")
    qs = urllib.parse.urlencode({"path": "cbl/EMPTY.cbl"})
    status, data, _ = _get(live_server, f"/api/source?{qs}")
    assert status == 200
    assert isinstance(data, dict)
    assert data["totalLines"] == 0
    assert data["startLine"] == 0
    assert data["endLine"] == 0
    assert data["lines"] == []
    assert data["truncated"] is False
    assert data["hasMore"] is False


# ---- Line slicing, pagination, form-feed preservation ----


def test_slicing_and_pagination(repo: Path, live_server: serve.MapServer) -> None:
    text = "\n".join(f"       LINE-{i:04d}." for i in range(1, 51)) + "\n"
    (repo / "cbl" / "PAGED.cbl").write_text(text, encoding="utf-8")

    qs = urllib.parse.urlencode({"path": "cbl/PAGED.cbl", "start": "10", "end": "20"})
    status, data, _ = _get(live_server, f"/api/source?{qs}")
    assert status == 200
    assert isinstance(data, dict)
    assert data["totalLines"] == 50
    assert data["startLine"] == 10
    assert data["endLine"] == 20
    assert len(data["lines"]) == 11
    assert "LINE-0010." in data["lines"][0]
    assert "LINE-0020." in data["lines"][-1]
    assert data["truncated"] is True
    assert data["hasMore"] is True

    # End past EOF clamps cleanly
    qs2 = urllib.parse.urlencode({"path": "cbl/PAGED.cbl", "start": "45", "end": "999"})
    status2, data2, _ = _get(live_server, f"/api/source?{qs2}")
    assert status2 == 200
    assert isinstance(data2, dict)
    assert data2["startLine"] == 45
    assert data2["endLine"] == 50
    assert data2["hasMore"] is False
    assert data2["truncated"] is True

    # Start past EOF returns empty slice cleanly
    qs3 = urllib.parse.urlencode({"path": "cbl/PAGED.cbl", "start": "200"})
    status3, data3, _ = _get(live_server, f"/api/source?{qs3}")
    assert status3 == 200
    assert isinstance(data3, dict)
    assert data3["lines"] == []
    assert data3["endLine"] == 0
    assert data3["hasMore"] is False


def test_default_window_caps_at_max_response_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source, "MAX_RESPONSE_LINES", 20)
    f = tmp_path / "BIG.cbl"
    f.write_text("\n".join(f"L{i}" for i in range(1, 51)) + "\n", encoding="utf-8")
    res = source.read_source_view(tmp_path, None, "BIG.cbl")
    assert res["totalLines"] == 50
    assert res["startLine"] == 1
    assert res["endLine"] == 20
    assert len(res["lines"]) == 20
    assert res["truncated"] is True
    assert res["hasMore"] is True


def test_response_char_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source, "MAX_RESPONSE_CHARS", 100)
    f = tmp_path / "WIDE.cbl"
    f.write_text("\n".join("A" * 40 for _ in range(10)) + "\n", encoding="utf-8")
    res = source.read_source_view(tmp_path, None, "WIDE.cbl")
    assert res["startLine"] == 1
    assert res["endLine"] == 2
    assert res["hasMore"] is True
    assert res["truncated"] is True


def test_form_feed_does_not_shift_line_numbers(repo: Path) -> None:
    content = "      * HEADER\fPAGE2\n       IDENTIFICATION DIVISION.\n"
    (repo / "cbl" / "FF.cbl").write_text(content, encoding="utf-8")
    res = source.read_source_view(repo, None, "cbl/FF.cbl")
    assert res["totalLines"] == 2
    assert "\f" in res["lines"][0]
    assert "IDENTIFICATION DIVISION." in res["lines"][1]


# ---- Encodings (EBCDIC, UTF-16, cp1252) & binary rejection ----


def test_ebcdic_cp037_member_decoded_cleanly(repo: Path) -> None:
    cobol = (
        "       IDENTIFICATION DIVISION.\n"
        "       PROGRAM-ID. EBCDIC1.\n"
        "       DATA DIVISION.\n"
        "       WORKING-STORAGE SECTION.\n"
        "       01  WS-VAL PIC X(10).\n"
        "       PROCEDURE DIVISION.\n"
        "       1000-MAIN.\n"
        "           GOBACK.\n"
    )
    ebcdic_bytes = cobol.replace("\n", "\x85").encode("cp037")
    (repo / "cbl" / "EBCDIC1.cbl").write_bytes(ebcdic_bytes)
    res = source.read_source_view(repo, None, "cbl/EBCDIC1.cbl")
    assert res["encoding"] == "cp037"
    assert res["totalLines"] == 8
    assert "PROGRAM-ID. EBCDIC1." in res["lines"][1]
    assert any(
        o["name"] == "1000-MAIN" and o["kind"] == "paragraph" and o["line"] == 7
        for o in res["outline"]
    )


def test_utf16_bom_and_cp1252_decoded_cleanly(repo: Path) -> None:
    (repo / "cbl" / "U16.cbl").write_bytes(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. U16.\n".encode("utf-16")
    )
    res_u16 = source.read_source_view(repo, None, "cbl/U16.cbl")
    assert res_u16["encoding"] == "utf-16"
    assert res_u16["totalLines"] == 2

    (repo / "cbl" / "WIN.cbl").write_bytes(
        b"      * CAF\xe9 PRICE \x80 10\n       IDENTIFICATION DIVISION.\n"
    )
    res_win = source.read_source_view(repo, None, "cbl/WIN.cbl")
    assert res_win["encoding"] == "cp1252"
    assert "CAFé" in res_win["lines"][0]
    assert "€" in res_win["lines"][0]


def test_binary_files_rejected_415(repo: Path, live_server: serve.MapServer) -> None:
    # PNG header with NUL bytes
    (repo / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00")
    status, data, _ = _get(live_server, "/api/source?path=logo.png")
    assert status == 415
    assert isinstance(data, dict) and data["code"] == "binary_file"

    # Binary bytes without NUL (high control-character ratio)
    (repo / "blob.bin").write_bytes(bytes(range(1, 256)) * 16)
    status2, data2, _ = _get(live_server, "/api/source?path=blob.bin")
    assert status2 == 415
    assert isinstance(data2, dict) and data2["code"] == "binary_file"


def test_oversized_file_rejected_413(
    repo: Path, live_server: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source, "MAX_FILE_BYTES", 1024)
    (repo / "cbl" / "HUGE.cbl").write_text("X" * 2048, encoding="utf-8")
    status, data, _ = _get(live_server, "/api/source?path=cbl/HUGE.cbl")
    assert status == 413
    assert isinstance(data, dict)
    assert data["code"] == "too_large"
    assert data["sizeBytes"] == 2048
    assert data["maxBytes"] == 1024


# ---- Security: traversal, symlinks, secrets, special files, auth ----


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../outside.txt",
        "cbl/../../etc/passwd",
        "cbl/..\\..\\etc\\passwd",
        "C:/Windows/win.ini",
        "cbl/foo\x00.cbl",
        "cbl/foo\nbar.cbl",
        "cbl/",
        ".",
    ],
)
def test_bad_paths_rejected_400(live_server: serve.MapServer, bad_path: str) -> None:
    qs = urllib.parse.urlencode({"path": bad_path})
    status, data, _ = _get(live_server, f"/api/source?{qs}")
    assert status == 400
    assert isinstance(data, dict) and data["code"] == "bad_request"


@pytest.mark.parametrize(
    "secret_rel",
    [
        ".git/config",
        ".lucille/floorplan/.cache/server.json",
        ".lucille/lucille-connections.db",
        ".env",
        ".env.local",
        "certs/server.pem",
        "certs/private.key",
        "certs/keystore.p12",
        "keys/id_rsa",
        "keys/id_ed25519",
        "sub/credentials.json",
        ".aws/credentials",
        ".ssh/config",
        ".netrc",
    ],
)
def test_secret_and_internal_paths_rejected_403(
    repo: Path, live_server: serve.MapServer, secret_rel: str
) -> None:
    target = repo / secret_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        target.write_text("SECRET=1\n", encoding="utf-8")
    qs = urllib.parse.urlencode({"path": secret_rel})
    status, data, _ = _get(live_server, f"/api/source?{qs}")
    assert status == 403
    assert isinstance(data, dict) and data["code"] == "forbidden"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks and FIFOs")
def test_symlink_escape_secret_symlink_loop_and_fifo_rejected_403(
    repo: Path, tmp_path: Path, live_server: serve.MapServer
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("top secret\n", encoding="utf-8")
    (repo / "cbl" / "escape.cbl").symlink_to(outside)

    status, data, _ = _get(live_server, "/api/source?path=cbl/escape.cbl")
    assert status == 403
    assert isinstance(data, dict) and data["code"] == "forbidden"

    # Symlink pointing to forbidden in-repo secret (.env)
    (repo / ".env").write_text("API_KEY=123\n", encoding="utf-8")
    (repo / "cbl" / "sneaky.cbl").symlink_to(repo / ".env")
    status2, data2, _ = _get(live_server, "/api/source?path=cbl/sneaky.cbl")
    assert status2 == 403
    assert isinstance(data2, dict) and data2["code"] == "forbidden"

    # Symlink loop
    a = repo / "cbl" / "loop_a.cbl"
    b = repo / "cbl" / "loop_b.cbl"
    a.symlink_to(b)
    b.symlink_to(a)
    status3, data3, _ = _get(live_server, "/api/source?path=cbl/loop_a.cbl")
    assert status3 == 403
    assert isinstance(data3, dict) and data3["code"] == "forbidden"

    # Valid in-repo symlink to normal file works
    (repo / "cbl" / "alias.cbl").symlink_to(repo / "cbl" / "ORDCALC.cbl")
    status4, data4, _ = _get(live_server, "/api/source?path=cbl/alias.cbl")
    assert status4 == 200
    assert isinstance(data4, dict) and data4["path"] == "cbl/alias.cbl"

    # FIFO special file must be refused without blocking
    fifo = repo / "cbl" / "pipe.cbl"
    os.mkfifo(fifo)
    status5, data5, _ = _get(live_server, "/api/source?path=cbl/pipe.cbl")
    assert status5 == 403
    assert isinstance(data5, dict) and data5["code"] == "forbidden"


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="requires O_NOFOLLOW")
def test_read_fd_bounded_refuses_leaf_symlink_o_nofollow(repo: Path) -> None:
    link = repo / "cbl" / "toctou_link.cbl"
    link.symlink_to(repo / "cbl" / "ORDCALC.cbl")
    with pytest.raises(source.SourceError) as exc_info:
        source._read_fd_bounded(link)
    assert exc_info.value.status == 403
    assert exc_info.value.code == "forbidden"


def test_stat_and_read_handles_resolve_errors_cleanly(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_resolve = Path.resolve

    def flaky_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "ORDCALC.cbl":
            return tmp_path / "escaped.cbl"
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", flaky_resolve)
    with pytest.raises(source.SourceError) as exc_info:
        source._stat_and_read(repo, "cbl/ORDCALC.cbl")
    assert exc_info.value.status == 403
    assert exc_info.value.code == "forbidden"


def test_missing_file_and_directory_return_404(live_server: serve.MapServer) -> None:
    status, data, _ = _get(live_server, "/api/source?path=cbl/DOESNOTEXIST.cbl")
    assert status == 404
    assert isinstance(data, dict) and data["code"] == "not_found"

    status2, data2, _ = _get(live_server, "/api/source?path=cbl")
    assert status2 == 404
    assert isinstance(data2, dict) and data2["code"] == "not_found"


@pytest.mark.parametrize(
    "query",
    [
        "path=cbl/ORDMAIN.cbl&start=0",
        "path=cbl/ORDMAIN.cbl&start=-1",
        "path=cbl/ORDMAIN.cbl&start=abc",
        "path=cbl/ORDMAIN.cbl&start=%C2%B2",  # Unicode superscript 2
        "path=cbl/ORDMAIN.cbl&end=0",
        "path=cbl/ORDMAIN.cbl&start=10&end=5",
        "path=cbl/ORDMAIN.cbl&outline=yes",
    ],
)
def test_invalid_query_params_return_400(
    live_server: serve.MapServer, query: str
) -> None:
    status, data, _ = _get(live_server, f"/api/source?{query}")
    assert status == 400
    assert isinstance(data, dict) and data["code"] == "bad_request"


def test_auth_host_and_origin_guards(live_server: serve.MapServer) -> None:
    url = "/api/source?path=cbl/ORDMAIN.cbl"
    assert _get(live_server, url, token=False)[0] == 403
    assert _get(live_server, url, token="wrong-token")[0] == 403
    assert _get(live_server, url, host="evil.example:4378")[0] == 403
    assert _get(live_server, url, origin="http://evil.example")[0] == 403


# ---- Outline extraction across languages ----


def test_outline_extraction_all_languages() -> None:
    cobol = [
        "      * comment line",
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. DEMO.",
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD  IN-FILE.",
        "       01  IN-REC PIC X(80).",
        "       01  FILLER PIC X(10).",
        "       WORKING-STORAGE SECTION.",
        "       01  WS-STATE PIC X.",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        "           PERFORM 1000-WORK.",
        "           GOBACK.",
        "       1000-WORK.",
        "           EXIT.",
    ]
    c_out = source.extract_outline(cobol, "COBOL", "program")
    assert [(o["name"], o["kind"], o["line"]) for o in c_out] == [
        ("IDENTIFICATION DIVISION", "division", 2),
        ("DATA DIVISION", "division", 4),
        ("FILE SECTION", "section", 5),
        ("IN-FILE", "fd", 6),
        ("IN-REC", "record", 7),
        ("WORKING-STORAGE SECTION", "section", 9),
        ("WS-STATE", "record", 10),
        ("PROCEDURE DIVISION", "division", 11),
        ("0000-MAIN", "paragraph", 12),
        ("1000-WORK", "paragraph", 15),
    ]

    jcl = [
        "//MYJOB  JOB (ACCT),'TEST'",
        "//* COMMENT",
        "//MYPROC PROC",
        "//STEP1  EXEC PGM=ORDMAIN",
        "//       EXEC PROC=SUBPROC",
    ]
    j_out = source.extract_outline(jcl, "JCL", "job")
    assert [(o["name"], o["kind"], o["line"]) for o in j_out] == [
        ("MYJOB", "job", 1),
        ("MYPROC", "proc", 3),
        ("STEP1", "step", 4),
        ("SUBPROC", "step", 5),
    ]

    pl1 = ["MAIN: PROC OPTIONS(MAIN);", "HELPER: ENTRY(X);"]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(pl1, "PL/I", "program")
    ] == [
        ("MAIN", "procedure"),
        ("HELPER", "entry"),
    ]

    asm = [
        "* comment",
        "         MACRO",
        "&LBL     MYMAC &A",
        "MYMOD    CSECT",
        "WORK     DSECT",
    ]
    assert [
        (o["name"], o["kind"], o["line"])
        for o in source.extract_outline(asm, "assembler", "program")
    ] == [
        ("MYMAC", "macro", 3),
        ("MYMOD", "csect", 4),
        ("WORK", "dsect", 5),
    ]

    bms = ["* bms", "ORDSET   DFHMSD TYPE=MAP", "ORDMAP   DFHMDI SIZE=(24,80)"]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(bms, "definition", "bms")
    ] == [
        ("ORDSET", "mapset"),
        ("ORDMAP", "map"),
    ]

    ddl = [
        "-- comment",
        "CREATE TABLE APP.ORDERS (ID INT);",
        "CREATE UNIQUE INDEX APP.IX1 ON APP.ORDERS(ID);",
    ]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(ddl, "definition", "ddl")
    ] == [
        ("APP.ORDERS", "table"),
        ("APP.IX1", "index"),
    ]

    dbd = ["* dbd", " DBD NAME=CUSTDB,ACCESS=HDAM", " SEGM NAME=CUSTSEG,BYTES=100"]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(dbd, "definition", "dbd")
    ] == [
        ("CUSTDB", "dbd"),
        ("CUSTSEG", "segment"),
    ]

    psb = [" PCB TYPE=DB,DBDNAME=CUSTDB", " PSBGEN PSBNAME=CUSTPSB"]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(psb, "definition", "psb")
    ] == [
        ("CUSTDB", "pcb"),
        ("CUSTPSB", "psb"),
    ]

    csd = [
        "* csd",
        "DEFINE TRANSACTION(ORD1) GROUP(SHOP) PROGRAM(ORDMAIN)",
        "DEFINE FILE(CUSTF) GROUP(SHOP)",
    ]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(csd, "definition", "csd")
    ] == [
        ("ORD1", "transaction"),
        ("CUSTF", "file"),
    ]

    rexx = ["/* REXX */", "Main:", "  call Helper", "Helper:", "  return"]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(rexx, "REXX", "exec")
    ] == [
        ("Main", "label"),
        ("Helper", "label"),
    ]

    mfs = [
        "* mfs",
        "FMT1     FMT",
        "         DPAGE",
        "MSG1     MSG TYPE=INPUT",
        "LP1      LPAGE",
    ]
    assert [
        (o["name"], o["kind"]) for o in source.extract_outline(mfs, "definition", "mfs")
    ] == [
        ("FMT1", "fmt"),
        ("DPAGE", "dpage"),
        ("MSG1", "msg"),
        ("LP1", "lpage"),
    ]

    assert source.extract_outline(["plain text"], "text", "file") == []


# ---- File-level COBOL fixed vs free detection & Area-A paragraph rule ----


def test_cobol_free_format_and_area_b_paragraph_fix() -> None:
    # Free-format COBOL with '-' and 'D' at index 6 and col-1 6-letter verbs
    free_cobol = [
        "*> Free-format COBOL sample",
        "IDENTIFICATION DIVISION.",
        "PROGRAM-ID. FREE1.",
        "PROCEDURE DIVISION.",
        "UPDATE-ACCOUNT.",
        "ACCEPT WS-IN.",
        "HANDLE-DATA.",
        "RETURN SORT-FILE.",
        "GOBACK.",
    ]
    out_free = source.extract_outline(free_cobol, "COBOL", "program")
    assert [(o["name"], o["kind"], o["line"]) for o in out_free] == [
        ("IDENTIFICATION DIVISION", "division", 2),
        ("PROCEDURE DIVISION", "division", 4),
        ("UPDATE-ACCOUNT", "paragraph", 5),
        ("HANDLE-DATA", "paragraph", 7),
    ]

    # Explicit >>SOURCE FORMAT directives
    assert (
        source._is_fixed_cobol_file([">>SOURCE FORMAT IS FREE", "       X."]) is False
    )
    assert (
        source._is_fixed_cobol_file([">>SOURCE FORMAT IS FIXED", "MOVE A TO B."])
        is True
    )

    # Fixed-format COBOL: Area B (col 12 = 4 spaces after col 7) must NOT match paragraph
    fixed_cobol = [
        "000100 IDENTIFICATION DIVISION.",
        "000200 PROGRAM-ID. FIXED1.",
        "000300 PROCEDURE DIVISION.",
        "000400 1000-MAIN.",
        "000500     MOVE A TO",
        "000600     WS-TOTAL.",
        "000700   2000-AREA-A.",
        "000800     GOBACK.",
    ]
    out_fixed = source.extract_outline(fixed_cobol, "COBOL", "program")
    paras = [o["name"] for o in out_fixed if o["kind"] == "paragraph"]
    assert paras == ["1000-MAIN", "2000-AREA-A"]


def test_outline_truncation_cap_across_languages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(source, "MAX_OUTLINE_ITEMS", 2)
    assert (
        len(
            source.extract_outline(
                [
                    "       PROCEDURE DIVISION.",
                    "       P1.",
                    "       P2.",
                    "       P3.",
                ],
                "COBOL",
                "program",
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                [
                    "//J1 JOB",
                    "//S1 EXEC PGM=A",
                    "//S2 EXEC PGM=B",
                    "// BAD",
                    "// EXEC",
                ],
                "JCL",
                "job",
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                ["A: PROC;", "X = 1;", "B: PROC;", "C: ENTRY;"], "PL/I", "program"
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                [
                    "         MACRO",
                    "123BAD",
                    "         MACRO",
                    "M1       &A",
                    "S1       CSECT",
                    "         CSECT",
                    "S2       DSECT",
                ],
                "assembler",
                "program",
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                ["NOOP", "A DFHMSD", "B DFHMDI", "C DFHMDI"], "definition", "bms"
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                [
                    "SELECT 1;",
                    "CREATE TABLE T1 (A INT);",
                    "CREATE TABLE T2 (A INT);",
                    "CREATE TABLE T3 (A INT);",
                ],
                "SQL",
                "ddl",
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                [
                    "NOOP",
                    " DBD ACCESS=HDAM",
                    " DBD NAME=D1",
                    " SEGM NAME=S1",
                    " SEGM NAME=S2",
                ],
                "definition",
                "dbd",
            )
        )
        == 2
    )
    assert (
        len(
            source.extract_outline(
                [
                    "OTHER",
                    "DEFINE PROGRAM(P1)",
                    "DEFINE PROGRAM(P2)",
                    "DEFINE PROGRAM(P3)",
                ],
                "definition",
                "csd",
            )
        )
        == 2
    )
    assert len(source.extract_outline(["A:", "B:", "C:"], "REXX", "exec")) == 2


# ---- Freshness: ETag, mtimeMs, and 304 Not Modified ----


def test_source_etag_mtime_and_304_not_modified(
    repo: Path, live_server: serve.MapServer
) -> None:
    target = repo / "cbl" / "FRESH.cbl"
    target.write_text("       IDENTIFICATION DIVISION.\n", encoding="utf-8")

    status, data, hdrs = _get(live_server, "/api/source?path=cbl/FRESH.cbl")
    assert status == 200
    assert isinstance(data, dict)
    etag = data["etag"]
    assert isinstance(etag, str) and etag.startswith('W/"')
    assert hdrs.get("etag") == etag
    assert isinstance(data["mtimeMs"], int) and data["mtimeMs"] > 0

    # Exact ETag -> 304 Not Modified with empty body
    st304, body304, hdrs304 = _get(
        live_server,
        "/api/source?path=cbl/FRESH.cbl",
        extra_headers={"If-None-Match": etag},
    )
    assert st304 == 304
    assert body304 == ""
    assert hdrs304.get("etag") == etag
    assert hdrs304.get("cache-control") == "no-store"

    # Strong comparison / comma-separated / wildcard also match
    strong = etag.removeprefix("W/")
    assert source.etag_matches(f'"other", {strong}', etag) is True
    assert source.etag_matches("*", etag) is True
    assert source.etag_matches('"mismatch"', etag) is False

    # Editing file changes ETag -> 200 with new content
    target.write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. FRESH.\n",
        encoding="utf-8",
    )
    st2, data2, hdrs2 = _get(
        live_server,
        "/api/source?path=cbl/FRESH.cbl",
        extra_headers={"If-None-Match": etag},
    )
    assert st2 == 200
    assert isinstance(data2, dict)
    assert data2["etag"] != etag
    assert hdrs2.get("etag") == data2["etag"]
    assert data2["totalLines"] == 2

    # Binary file still returns 415 even with If-None-Match: *
    (repo / "bin.dat").write_bytes(b"\x00\x01\x02\x03")
    st_bin, data_bin, _ = _get(
        live_server,
        "/api/source?path=bin.dat",
        extra_headers={"If-None-Match": "*"},
    )
    assert st_bin == 415
    assert isinstance(data_bin, dict) and data_bin["code"] == "binary_file"


# ---- Smart centering (?line=N) ----


def test_source_line_centering_and_wide_char_cap(
    repo: Path, live_server: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source, "MAX_RESPONSE_LINES", 10)
    text = "\n".join(f"L{i:03d}" for i in range(1, 51)) + "\n"
    (repo / "cbl" / "CENTER.cbl").write_text(text, encoding="utf-8")

    # Center around line 25
    st, data, _ = _get(live_server, "/api/source?path=cbl/CENTER.cbl&line=25")
    assert st == 200 and isinstance(data, dict)
    assert data["startLine"] <= 25 <= data["endLine"]
    assert len(data["lines"]) == 10
    assert data["truncated"] is True
    assert data["hasMore"] is True

    # Center near EOF (line 49) backfills upward to keep full window
    st_eof, data_eof, _ = _get(live_server, "/api/source?path=cbl/CENTER.cbl&line=49")
    assert st_eof == 200 and isinstance(data_eof, dict)
    assert data_eof["startLine"] == 41
    assert data_eof["endLine"] == 50
    assert data_eof["hasMore"] is False

    # Line past EOF clamps to EOF tail window
    st_past, data_past, _ = _get(
        live_server, "/api/source?path=cbl/CENTER.cbl&line=999"
    )
    assert st_past == 200 and isinstance(data_past, dict)
    assert data_past["endLine"] == 50

    # Wide file hitting MAX_RESPONSE_CHARS still guarantees target line in window
    monkeypatch.setattr(source, "MAX_RESPONSE_LINES", 5000)
    monkeypatch.setattr(source, "MAX_RESPONSE_CHARS", 250)
    wide = "\n".join(f"{i:04d}-" + ("X" * 45) for i in range(1, 41)) + "\n"
    (repo / "cbl" / "WIDE2.cbl").write_text(wide, encoding="utf-8")
    st_w, data_w, _ = _get(live_server, "/api/source?path=cbl/WIDE2.cbl&line=20")
    assert st_w == 200 and isinstance(data_w, dict)
    assert data_w["startLine"] <= 20 <= data_w["endLine"]
    assert any(ln.startswith("0020-") for ln in data_w["lines"])

    # Empty file + invalid line param
    (repo / "cbl" / "EMPTY2.cbl").write_text("", encoding="utf-8")
    st_e, data_e, _ = _get(live_server, "/api/source?path=cbl/EMPTY2.cbl&line=5")
    assert st_e == 200 and isinstance(data_e, dict) and data_e["lines"] == []
    assert _get(live_server, "/api/source?path=cbl/CENTER.cbl&line=0")[0] == 400
    assert _get(live_server, "/api/source?path=cbl/CENTER.cbl&line=abc")[0] == 400
    with pytest.raises(source.SourceError):
        source._slice_centered(["a"], 0)


# ---- Symbol resolution (?symbol=&kind=) ----


def test_source_symbol_resolution_unique_ambiguous_and_missing(
    live_server: serve.MapServer,
) -> None:
    st, data, _ = _get(live_server, "/api/source?symbol=ordmain")
    assert st == 200 and isinstance(data, dict)
    assert data["path"] == "cbl/ORDMAIN.cbl"

    st_k, data_k, _ = _get(live_server, "/api/source?symbol=ORDMAIN&kind=program")
    assert st_k == 200 and isinstance(data_k, dict)
    assert data_k["path"] == "cbl/ORDMAIN.cbl"

    st_wrong_kind, data_wk, _ = _get(
        live_server, "/api/source?symbol=ORDMAIN&kind=copybook"
    )
    assert st_wrong_kind == 404
    assert isinstance(data_wk, dict) and data_wk["code"] == "not_found"

    st_miss, data_miss, _ = _get(live_server, "/api/source?symbol=NO_SUCH_SYM")
    assert st_miss == 404
    assert isinstance(data_miss, dict) and data_miss["code"] == "not_found"

    # Ambiguous symbol -> 409 with sorted candidates
    graph = {
        "files": [
            "not-a-dict",
            {"p": ""},
            {"p": "b/DUP.cbl", "name": "DUP", "kind": "program"},
            {"p": "a/DUP.cpy", "name": "DUP", "kind": "copybook"},
        ]
    }
    with pytest.raises(source.SourceError) as exc_info:
        source.resolve_symbol_path(graph, "dup")
    assert exc_info.value.status == 409
    assert exc_info.value.code == "ambiguous"
    assert exc_info.value.extra["candidates"] == ["a/DUP.cpy", "b/DUP.cbl"]
    # Disambiguated with kind
    assert source.resolve_symbol_path(graph, "dup", kind="copybook") == "a/DUP.cpy"
    # Empty symbol
    with pytest.raises(source.SourceError) as empty_exc:
        source.resolve_symbol_path(graph, "   ")
    assert empty_exc.value.status == 400


# ---- Raw decoded download (?format=raw) ----


def test_source_format_raw_download_and_ebcdic(
    repo: Path, live_server: serve.MapServer
) -> None:
    cobol = "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. RAW1.\n"
    (repo / "cbl" / "RAW1.cbl").write_bytes(cobol.replace("\n", "\x85").encode("cp037"))

    st, body, hdrs = _get(
        live_server,
        "/api/source?path=cbl/RAW1.cbl&format=raw",
        extra_headers={"If-None-Match": "*"},
    )
    assert st == 200
    assert isinstance(body, str)
    assert "PROGRAM-ID. RAW1." in body
    assert "text/plain" in hdrs.get("content-type", "")
    assert hdrs.get("content-disposition") == 'attachment; filename="RAW1.cbl"'
    assert hdrs.get("x-content-type-options") == "nosniff"
    assert hdrs.get("cache-control") == "no-store"
    assert hdrs.get("etag", "").startswith('W/"')

    # Raw via ?symbol=
    st_s, body_s, hdrs_s = _get(live_server, "/api/source?symbol=ORDMAIN&format=raw")
    assert st_s == 200 and isinstance(body_s, str) and "ORDMAIN" in body_s
    assert hdrs_s.get("content-disposition") == 'attachment; filename="ORDMAIN.cbl"'

    # Invalid format -> 400
    st_bad, data_bad, _ = _get(
        live_server, "/api/source?path=cbl/ORDMAIN.cbl&format=xml"
    )
    assert st_bad == 400
    assert isinstance(data_bad, dict) and data_bad["code"] == "bad_request"


# ---- Whole-file search (GET /api/source/search) ----


def test_source_search_literal_regex_caps_and_guards(
    repo: Path, live_server: serve.MapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = (
        "       IDENTIFICATION DIVISION.\n"
        "       PERFORM 1000-CALC.\n"
        "       perform 2000-calc.\n"
        "       MOVE 'calc' TO WS-CALC.\n"
    )
    (repo / "cbl" / "SEARCH1.cbl").write_text(sample, encoding="utf-8")

    # Case-insensitive literal search
    qs = urllib.parse.urlencode({"path": "cbl/SEARCH1.cbl", "q": "calc"})
    st, data, _ = _get(live_server, f"/api/source/search?{qs}")
    assert st == 200 and isinstance(data, dict)
    assert data["path"] == "cbl/SEARCH1.cbl"
    assert data["query"] == "calc"
    assert data["caseSensitive"] is False
    assert data["regex"] is False
    assert data["totalMatches"] == 4
    assert data["truncated"] is False
    assert [m["line"] for m in data["matches"]] == [2, 3, 4, 4]

    # Case-sensitive literal search
    qs_cs = urllib.parse.urlencode(
        {"path": "cbl/SEARCH1.cbl", "q": "CALC", "case": "1"}
    )
    st2, data2, _ = _get(live_server, f"/api/source/search?{qs_cs}")
    assert st2 == 200 and isinstance(data2, dict)
    assert data2["caseSensitive"] is True
    assert data2["totalMatches"] == 2
    assert [m["line"] for m in data2["matches"]] == [2, 4]

    # Regex search
    qs_re = urllib.parse.urlencode(
        {"path": "cbl/SEARCH1.cbl", "q": r"\d{4}-CALC", "regex": "1"}
    )
    st3, data3, _ = _get(live_server, f"/api/source/search?{qs_re}")
    assert st3 == 200 and isinstance(data3, dict)
    assert data3["regex"] is True
    assert [m["line"] for m in data3["matches"]] == [2, 3]

    # Zero-length regex does not infinite-loop and respects cap
    monkeypatch.setattr(source, "MAX_SEARCH_MATCHES", 5)
    qs_zl = urllib.parse.urlencode({"path": "cbl/SEARCH1.cbl", "q": "^", "regex": "1"})
    st_zl, data_zl, _ = _get(live_server, f"/api/source/search?{qs_zl}")
    assert st_zl == 200 and isinstance(data_zl, dict)
    assert data_zl["totalMatches"] == 4

    qs_cap = urllib.parse.urlencode(
        {"path": "cbl/SEARCH1.cbl", "q": "a*", "regex": "1"}
    )
    st_cap, data_cap, _ = _get(live_server, f"/api/source/search?{qs_cap}")
    assert st_cap == 200 and isinstance(data_cap, dict)
    assert data_cap["totalMatches"] == 5
    assert data_cap["truncated"] is True

    # Invalid inputs -> 400
    assert _get(live_server, "/api/source/search?path=cbl/SEARCH1.cbl")[0] == 400
    assert _get(live_server, "/api/source/search?path=cbl/SEARCH1.cbl&q=")[0] == 400
    qs_bad_re = urllib.parse.urlencode(
        {"path": "cbl/SEARCH1.cbl", "q": "[unclosed", "regex": "1"}
    )
    st_bad, data_bad, _ = _get(live_server, f"/api/source/search?{qs_bad_re}")
    assert (
        st_bad == 400
        and isinstance(data_bad, dict)
        and data_bad["code"] == "bad_request"
    )
    assert (
        _get(live_server, "/api/source/search?path=cbl/SEARCH1.cbl&q=x&case=yes")[0]
        == 400
    )
    qs_long = urllib.parse.urlencode(
        {"path": "cbl/SEARCH1.cbl", "q": "A" * (source.MAX_SEARCH_QUERY_CHARS + 1)}
    )
    assert _get(live_server, f"/api/source/search?{qs_long}")[0] == 400

    # Auth / secret guards apply to /api/source/search
    assert _get(live_server, f"/api/source/search?{qs}", token=False)[0] == 403
    assert _get(live_server, "/api/source/search?path=.git/config&q=a")[0] == 403


# ---- Security hardening: custom --out inside repo, expanded denylist, m: prefix ----


def test_custom_out_dir_inside_repo_is_excluded(repo: Path) -> None:
    custom_out = repo / "custom-map-out"
    assert main(["build", str(repo), "--out", str(custom_out), "--no-progress"]) == 0
    (custom_out / ".cache").mkdir(parents=True, exist_ok=True)
    (custom_out / ".cache" / "server.json").write_text(
        '{"token":"secret"}', encoding="utf-8"
    )

    state = serve.MapServer(repo, custom_out, cli=None, code_viewer=True)
    http = serve.start(state, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        for blocked in (
            "custom-map-out/graph.json",
            "custom-map-out/.cache/server.json",
        ):
            qs = urllib.parse.urlencode({"path": blocked})
            st, data, _ = _get(state, f"/api/source?{qs}")
            assert st == 403 and isinstance(data, dict) and data["code"] == "forbidden"
            st_r, _, _ = _get(state, f"/api/source?{qs}&format=raw")
            assert st_r == 403
            st_s, _, _ = _get(state, f"/api/source/search?{qs}&q=token")
            assert st_s == 403
        # Normal repo file still served
        assert _get(state, "/api/source?path=cbl/ORDMAIN.cbl")[0] == 200
    finally:
        http.stopping.set()
        http.shutdown()
        http.server_close()


@pytest.mark.parametrize(
    "secret_rel",
    [
        ".pgpass",
        ".envrc",
        ".htpasswd",
        ".my.cnf",
        "tls/client.p8",
        "tls/store.jceks",
        "gsk/key.kdb",
        "gsk/key.sth",
    ],
)
def test_expanded_secret_denylist(secret_rel: str) -> None:
    assert source.is_forbidden_path(secret_rel) is True


def test_module_prefix_and_extra_extensions(repo: Path) -> None:
    assert source.normalize_source_path("m:cbl/ORDMAIN.cbl") == "cbl/ORDMAIN.cbl"
    (repo / "extra.cntl").write_text("//J1 JOB\n", encoding="utf-8")
    (repo / "extra.mlc").write_text("M1 CSECT\n", encoding="utf-8")
    res_j = source.read_source_view(repo, None, "extra.cntl")
    res_a = source.read_source_view(repo, None, "extra.mlc")
    assert (res_j["language"], res_j["kind"]) == ("JCL", "job")
    assert (res_a["language"], res_a["kind"]) == ("assembler", "program")


# ---- Encoding & I/O edge-case branch coverage ----


def test_detect_codec_past_64kb_fallbacks_and_large_binary_sample(
    tmp_path: Path,
) -> None:
    # First 64KB pure ASCII, byte past 64KB is valid cp1252 (€ = 0x80)
    prefix = b"A" * (65 * 1024)
    assert source._detect_codec(prefix + b"\x80") == "cp1252"
    # Byte past 64KB is undefined in cp1252 (0x81) -> latin-1 fallback
    assert source._detect_codec(prefix + b"\x81") == "latin-1"
    # _is_binary on >64KB valid text exercises sample tail trimming
    assert source._is_binary(prefix + b"HELLO\n", "utf-8") is False


def test_io_error_branches_and_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "demo.cbl"
    f.write_text("       IDENTIFICATION DIVISION.\n", encoding="utf-8")

    # normalize_source_path edge cases
    assert source.is_forbidden_path("") is True
    with pytest.raises(source.SourceError):
        source.normalize_source_path("./.")
    with pytest.raises(source.SourceError):
        source._slice_lines(["a"], 0, None)

    # _open_regular_bytes PermissionError and generic OSError
    def raise_perm(_p: Any) -> Any:
        raise PermissionError("no perm")

    monkeypatch.setattr(os, "stat", raise_perm)
    with pytest.raises(source.SourceError) as e_perm:
        source._open_regular_bytes(f)
    assert e_perm.value.status == 403

    def raise_oserr(_p: Any) -> Any:
        raise OSError("io err")

    monkeypatch.setattr(os, "stat", raise_oserr)
    with pytest.raises(source.SourceError) as e_os:
        source._open_regular_bytes(f)
    assert e_os.value.status == 404

    # _read_fd_bounded FileNotFoundError & PermissionError
    def open_fnf(_p: Any, _fl: int) -> int:
        raise FileNotFoundError("gone")

    monkeypatch.setattr(os, "open", open_fnf)
    with pytest.raises(source.SourceError) as e_fnf:
        source._read_fd_bounded(f)
    assert e_fnf.value.status == 404

    def open_perm(_p: Any, _fl: int) -> int:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "open", open_perm)
    with pytest.raises(source.SourceError) as e_operm:
        source._read_fd_bounded(f)
    assert e_operm.value.status == 403


def test_read_fd_bounded_includes_o_binary_when_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    png = tmp_path / "sample.png"
    raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    png.write_bytes(raw_bytes)
    fake_o_binary = 1 << 29
    seen_flags: list[int] = []
    real_open = os.open

    def spy_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        seen_flags.append(flags)
        return real_open(path, flags & ~fake_o_binary, *args, **kwargs)

    monkeypatch.setattr(os, "O_BINARY", fake_o_binary, raising=False)
    monkeypatch.setattr(os, "open", spy_open)
    fdata = source._read_fd_bounded(png)
    assert seen_flags and (seen_flags[0] & fake_o_binary) == fake_o_binary
    assert fdata.raw_bytes == raw_bytes


def test_source_format_raw_non_latin1_filename_rfc5987(
    repo: Path, live_server: serve.MapServer
) -> None:
    fname = "order\u2013report.cbl"
    (repo / "cbl" / fname).write_text(
        "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. EN1.\n",
        encoding="utf-8",
    )
    qs = urllib.parse.urlencode({"path": f"cbl/{fname}", "format": "raw"})
    st, body, hdrs = _get(live_server, f"/api/source?{qs}")
    assert st == 200
    assert isinstance(body, str) and "PROGRAM-ID. EN1." in body
    cd = hdrs.get("content-disposition", "")
    assert cd == (
        'attachment; filename="orderreport.cbl"; '
        "filename*=UTF-8''order%E2%80%93report.cbl"
    )
    cd.encode("latin-1")

    assert source._safe_download_name('a"b\\c/d;e.cbl') == "abcde.cbl"
    assert source._safe_download_name("日本語") == "source.txt"
    assert (
        source.content_disposition_header('a;b"c.cbl')
        == 'attachment; filename="abc.cbl"'
    )
    assert (
        source.content_disposition_header("a\x85b.cbl")
        == 'attachment; filename="ab.cbl"'
    )
    assert source.content_disposition_header("日本語") == (
        'attachment; filename="source.txt"; '
        "filename*=UTF-8''%E6%97%A5%E6%9C%AC%E8%AA%9E"
    )


def test_source_search_timeout_returns_truncated(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "cbl" / "SLOW.cbl").write_text(
        "\n".join(f"       MOVE A TO WS-{i:04d}." for i in range(20)) + "\n",
        encoding="utf-8",
    )
    # Zero budget truncates immediately
    res_zero = source.search_source(repo, "cbl/SLOW.cbl", "MOVE", timeout_s=0.0)
    assert res_zero["truncated"] is True
    assert res_zero["totalMatches"] == 0

    # Advancing monotonic clock mid-scan returns partial matches with truncated=True
    ticks = iter([100.0, 100.1, 100.2, 106.0])
    monkeypatch.setattr(source.time, "monotonic", lambda: next(ticks, 106.0))
    res_mid = source.search_source(repo, "cbl/SLOW.cbl", "MOVE", timeout_s=5.0)
    assert res_mid["truncated"] is True
    assert res_mid["totalMatches"] == 1


def test_cobol_and_jcl_enriched_analysis_fields() -> None:
    cobol_lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. ENRICH1.",
        "       ENVIRONMENT DIVISION.",
        "       INPUT-OUTPUT SECTION.",
        "       FILE-CONTROL.",
        "           SELECT ORD-FILE ASSIGN TO UT-S-ORDMAST.",
        "           SELECT RPT-FILE ASSIGN TO RPTOUT.",
        "       DATA DIVISION.",
        "       FILE SECTION.",
        "       FD  ORD-FILE.",
        "       01  ORD-REC PIC X(80).",
        "       FD  RPT-FILE.",
        "       01  RPT-REC PIC X(80).",
        "       SD  SORT-FILE.",
        "       WORKING-STORAGE SECTION.",
        "           EXEC SQL DECLARE C1 CURSOR FOR",
        "               SELECT ID FROM PROD.ORDERS FOR UPDATE OF ID",
        "           END-EXEC.",
        "       LINKAGE SECTION.",
        "       01  LK-AREA PIC X(10).",
        "       PROCEDURE DIVISION",
        "           USING LK-AREA.",
        "       0000-MAIN.",
        "           OPEN INPUT ORD-FILE WITH NO REWIND OUTPUT RPT-FILE.",
        "           OPEN INPUT ORD-FILE MOVE 'A' TO LK-AREA.",
        "           MOVE OPEN TO LK-AREA.",
        "           DISPLAY 'CALL \"FAKE\" EXEC SQL DELETE FROM FAKE'.",
        "           CALL 'SUBONE'.",
        '           CALL "SUBTWO" USING LK-AREA.',
        "           EXEC CICS LINK PROGRAM('CICS1') END-EXEC.",
        "           EXEC CICS XCTL",
        '               PROGRAM("CICS2")',
        "           END-EXEC.",
        "           EXEC CICS RETURN END-EXEC.",
        "           EXEC CICS LINK PROGRAM(WS-DYN) END-EXEC.",
        "           EXEC SQL INSERT INTO ORDERS (A) VALUES (1) END-EXEC.",
        "           EXEC SQL",
        "               -- update order status",
        '               UPDATE "PROD"."ORDERS"',
        "                  SET STATUS = 'SELECT FROM FAKE'",
        "           END-EXEC.",
        "           EXEC SQL",
        "               DELETE FROM ORDERS",
        "                WHERE ID IN (SELECT ID FROM ARCHIVE JOIN AUDIT ON 1=1)",
        "           END-EXEC.",
        "           READ ORD-FILE INTO ORD-REC AT END CONTINUE.",
        "           READ FROM.",
        "           WRITE RPT-REC FROM ORD-REC.",
        "           REWRITE ORD-REC.",
        "           DELETE ORD-FILE.",
        "           EXEC SQL SELECT X FROM UNCLOSED",
    ]
    ana = source.extract_analysis(cobol_lines, "COBOL")
    assert ana["linkageLine"] == 19
    assert ana["procLine"] == 21
    assert ana["procUsingLine"] == 22
    assert ana["fds"] == [
        {"fileName": "ORD-FILE", "line": 10},
        {"fileName": "RPT-FILE", "line": 12},
    ]
    assert ana["calls"] == [
        {"target": "SUBONE", "kind": "CALL", "line": 28},
        {"target": "SUBTWO", "kind": "CALL", "line": 29},
        {"target": "CICS1", "kind": "CICS_LINK", "line": 30},
        {"target": "CICS2", "kind": "CICS_XCTL", "line": 31},
    ]
    assert ana["sqlOps"] == [
        {"table": "PROD.ORDERS", "op": "SELECT", "line": 16},
        {"table": "ORDERS", "op": "INSERT", "line": 36},
        {"table": "PROD.ORDERS", "op": "UPDATE", "line": 37},
        {"table": "ORDERS", "op": "DELETE", "line": 42},
        {"table": "ARCHIVE", "op": "SELECT", "line": 42},
        {"table": "AUDIT", "op": "SELECT", "line": 42},
        {"table": "UNCLOSED", "op": "SELECT", "line": 51},
    ]
    assert ana["fileOps"] == [
        {"fileName": "ORD-FILE", "op": "OPEN", "line": 24},
        {"fileName": "RPT-FILE", "op": "OPEN", "line": 24},
        {"fileName": "ORD-FILE", "op": "OPEN", "line": 25},
        {"fileName": "ORD-FILE", "op": "READ", "line": 46},
        {"fileName": "RPT-REC", "op": "WRITE", "line": 48},
        {"fileName": "ORD-REC", "op": "REWRITE", "line": 49},
        {"fileName": "ORD-FILE", "op": "DELETE", "line": 50},
    ]

    # Single-line PROCEDURE DIVISION USING, and PROCEDURE DIVISION without USING
    ana_one = source.extract_analysis(
        ["       PROCEDURE DIVISION USING LK-1.", "       GOBACK."], "COBOL"
    )
    assert ana_one["procLine"] == 1
    assert ana_one["procUsingLine"] == 1
    ana_nouse = source.extract_analysis(
        ["       PROCEDURE DIVISION", "           RETURNING WS-RC.", "       GOBACK."],
        "COBOL",
    )
    assert ana_nouse["procLine"] == 1
    assert ana_nouse["procUsingLine"] is None

    # cobol_code_lines helper strips comments & blank lines
    code_rows = source.cobol_code_lines(["      * COMMENT", "", "       01  A PIC X."])
    assert len(code_rows) == 1 and code_rows[0][0] == 3

    # JCL steps + DISP mode inference + multi-line DSN/DISP in either order
    jcl_lines = [
        "//PREDD    DD  DSN=PROD.PRE.FILE,DISP=SHR",
        "//S1       EXEC PGM=ORDWRT",
        "//OUT1     DD  DSN=PROD.OUT.ONE,",
        "//             DISP=(NEW,CATLG,DELETE)",
        "//MOD1     DD  DISP=MOD,DSN=PROD.LOG.DATA",
        "//OLD1     DD  DISP=(OLD,KEEP),",
        "//             UNIT=SYSDA,",
        "//             DSN=PROD.UPD.DATA",
        "//DEF1     DD  DSN=PROD.DEFAULT.DATA",
        "//S2       EXEC POSPROC,PARM='A'",
        "//S3       EXEC COND=(0,NE)",
    ]
    jcl_ana = source.extract_analysis(jcl_lines, "JCL")
    assert len(jcl_ana["dds"]) == 5
    assert jcl_ana["steps"] == [
        {
            "step": "S1",
            "pgm": "ORDWRT",
            "proc": "",
            "line": 2,
            "dds": [
                {
                    "dd": "OUT1",
                    "dsn": "PROD.OUT.ONE",
                    "disp": "(NEW,CATLG,DELETE)",
                    "mode": "write",
                    "line": 3,
                },
                {
                    "dd": "MOD1",
                    "dsn": "PROD.LOG.DATA",
                    "disp": "MOD",
                    "mode": "write",
                    "line": 5,
                },
                {
                    "dd": "OLD1",
                    "dsn": "PROD.UPD.DATA",
                    "disp": "(OLD,KEEP)",
                    "mode": "both",
                    "line": 6,
                },
                {
                    "dd": "DEF1",
                    "dsn": "PROD.DEFAULT.DATA",
                    "disp": "",
                    "mode": "read",
                    "line": 9,
                },
            ],
        },
        {"step": "S2", "pgm": "", "proc": "POSPROC", "line": 10, "dds": []},
        {"step": "S3", "pgm": "", "proc": "", "line": 11, "dds": []},
    ]


def test_source_etag_varies_by_slice_outline_and_raw(
    repo: Path, live_server: serve.MapServer
) -> None:
    text = "\n".join(f"       LINE-{i:02d}." for i in range(1, 21)) + "\n"
    (repo / "cbl" / "SLICE.cbl").write_text(text, encoding="utf-8")

    st1, d1, hdr1 = _get(live_server, "/api/source?path=cbl/SLICE.cbl&start=1&end=5")
    assert st1 == 200 and isinstance(d1, dict)
    etag_1_5 = d1["etag"]
    assert etag_1_5.endswith('-1-5-1"')
    assert hdr1.get("etag") == etag_1_5

    # Same window with matching ETag -> 304 Not Modified
    st304, body304, hdr304 = _get(
        live_server,
        "/api/source?path=cbl/SLICE.cbl&start=1&end=5",
        extra_headers={"If-None-Match": etag_1_5},
    )
    assert st304 == 304
    assert body304 == ""
    assert hdr304.get("etag") == etag_1_5

    # Different slice window with previous ETag -> 200 OK (never false 304)
    st2, d2, hdr2 = _get(
        live_server,
        "/api/source?path=cbl/SLICE.cbl&start=6&end=10",
        extra_headers={"If-None-Match": etag_1_5},
    )
    assert st2 == 200 and isinstance(d2, dict)
    assert d2["startLine"] == 6 and d2["endLine"] == 10
    assert d2["etag"] != etag_1_5
    assert d2["etag"].endswith('-6-10-1"')
    assert hdr2.get("etag") == d2["etag"]

    # Same slice window with outline=0 -> 200 OK with distinct ETag
    st3, d3, _ = _get(
        live_server,
        "/api/source?path=cbl/SLICE.cbl&start=1&end=5&outline=0",
        extra_headers={"If-None-Match": etag_1_5},
    )
    assert st3 == 200 and isinstance(d3, dict)
    assert d3["etag"] != etag_1_5
    assert d3["etag"].endswith('-1-5-0"')

    # Raw download has distinct -raw ETag
    st_raw, _raw_body, hdr_raw = _get(
        live_server, "/api/source?path=cbl/SLICE.cbl&format=raw"
    )
    assert st_raw == 200
    assert hdr_raw.get("etag", "").endswith('-raw"')
    assert hdr_raw.get("etag") != etag_1_5


def test_consume_cobol_exec_masks_preceding_string_literal_with_same_length() -> None:
    lines = [
        "       IDENTIFICATION DIVISION.",
        "       PROGRAM-ID. MASK1.",
        "       PROCEDURE DIVISION.",
        "       0000-MAIN.",
        '       DISPLAY "EXEC SQL" EXEC SQL SELECT X FROM T1 END-EXEC.',
        "       DISPLAY 'EXEC SQL' EXEC SQL",
        "           INSERT INTO T2 (A) VALUES ('END-EXEC')",
        "       END-EXEC.",
        "       EXEC SQL UPDATE T3 SET X = 'END-EXEC' END-EXEC.",
        "       GOBACK.",
    ]
    ana = source.extract_analysis(lines, "COBOL")
    assert ana["sqlOps"] == [
        {"table": "T1", "op": "SELECT", "line": 5},
        {"table": "T2", "op": "INSERT", "line": 6},
        {"table": "T3", "op": "UPDATE", "line": 9},
    ]
