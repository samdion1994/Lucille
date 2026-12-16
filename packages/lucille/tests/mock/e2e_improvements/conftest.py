"""Shared fixtures and opaque-box helpers for the 4-tier E2E improvements suite.

Every helper drives Lucille strictly through its public APIs, CLI entry points,
real POSIX shells, real Python subprocesses, real SQLite/VSAM/CICS/IMS/broker
instances, real ephemeral HTTP servers, and real MCP JSON-RPC stdio — with zero
dependency on a local ``cobc`` binary or Docker daemon.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from lucille.mock.project import copybook_aliases
from lucille.mock.runtime import native_toolchain
from lucille.mock.runtime.broker import BrokerRequest, BrokerResponse
from lucille.mock.runtime.cics_session import CicsSession
from lucille.mock.runtime.cics_wire import CicsJournal, CicsTask
from lucille.mock.runtime.ims_session import ImsRun
from lucille.mock.runtime.ims_wire import ImsTask

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES_DIR = PACKAGE_ROOT / "examples" / "mock"
REAL_WORLD_DIR = EXAMPLES_DIR / "real-world"

_ENV_VARS_TO_CLEAR = (
    "LUCILLE_MOCK_NO_CACHE",
    "LUCILLE_MOCK_CURRENT_DATE",
    "COB_CURRENT_DATE",
    "LUCILLE_MOCK_GNUCOBOL_HOME",
    "COB_CC",
    "COB_CFLAGS",
    "COB_LDFLAGS",
    "COB_LIBS",
    "COB_CONFIG_DIR",
    "COB_COPY_DIR",
    "COB_LIBRARY_PATH",
)


@pytest.fixture(autouse=True)
def _isolate_mock_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Keep host caches, staging roots, toolchain caches, and env vars isolated."""
    cache_dir = tmp_path / "binary-cache"
    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache_dir.chmod(0o700)

    staging_dir = tmp_path / "alias-staging"
    staging_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("LUCILLE_MOCK_BINARY_CACHE_DIR", str(cache_dir))
    for var in _ENV_VARS_TO_CLEAR:
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setattr(copybook_aliases, "STAGING_ROOT", staging_dir)
    monkeypatch.setattr(native_toolchain, "_VERSION_CACHE", {})
    monkeypatch.setattr(native_toolchain, "_VERSION_FAILURES", {})
    native_toolchain._cobc_info.cache_clear()
    try:
        yield
    finally:
        native_toolchain._cobc_info.cache_clear()


def write_cobol_and_cut(
    root: Path,
    *,
    name: str = "DEMO",
    cobol: str,
    cut: str,
    copybooks: dict[str, str] | None = None,
) -> tuple[Path, Path, Path | None]:
    """Write a ``.cbl`` program, ``.cut`` suite, and optional copybooks in *root*."""
    root.mkdir(parents=True, exist_ok=True)
    cbl_path = root / f"{name}.cbl"
    cut_path = root / f"{name}.cut"
    cbl_path.write_text(cobol, encoding="utf-8")
    cut_path.write_text(cut, encoding="utf-8")
    cpy_dir: Path | None = None
    if copybooks:
        cpy_dir = root / "copybooks"
        cpy_dir.mkdir(parents=True, exist_ok=True)
        for cpy_name, content in copybooks.items():
            (cpy_dir / cpy_name).write_text(content, encoding="utf-8")
    return cbl_path, cut_path, cpy_dir


def run_traced_shell(
    script: str,
    *,
    tmp_path: Path,
    py_code: str,
    cap: int = 4096,
    stdin_data: bytes = b"",
    extra_env: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[subprocess.CompletedProcess[bytes], Path]:
    """Execute a POSIX ``sh -c <script>`` traced wrapper around a real Python child."""
    fifo_path = tmp_path / "trace.fifo"
    dst_path = tmp_path / "trace.out"
    env = dict(os.environ)
    env["TRACE_FIFO"] = str(fifo_path)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [
            "/bin/sh",
            "-c",
            script,
            "sh",
            str(fifo_path),
            str(dst_path),
            str(cap),
            sys.executable,
            "-c",
            py_code,
        ],
        input=stdin_data,
        capture_output=True,
        env=env,
        timeout=timeout,
    )
    return proc, dst_path


class CicsWireDriver:
    """Opaque-box driver sending COBOL wire requests to a real :class:`CicsTask`."""

    def __init__(
        self,
        session: CicsSession | None = None,
        *,
        program: str = "DEMO",
        journal: CicsJournal | None = None,
        layout: Any = None,
        program_known: Any = None,
    ) -> None:
        self.session = session if session is not None else CicsSession()
        self.journal = journal if journal is not None else CicsJournal()
        self.task = CicsTask(
            self.session,
            program,
            self.journal,
            layout=layout,
            program_known=program_known,
        )
        self.seq = 0

    def send(self, key: str, **fields: str) -> BrokerResponse:
        self.seq += 1
        cleaned = {k.rstrip("_"): v for k, v in fields.items()}
        return self.task.handle(BrokerRequest(self.seq, "CICS", key, cleaned))

    def start_task(self) -> BrokerResponse:
        return self.send("TASK")

    def put(self, name: str, data: bytes) -> BrokerResponse:
        return self.send("PUT", N=name, X=data.hex())

    def command(self, verb: str, *, line: str = "10", **fields: str) -> int:
        return int(self.send(verb, LINE=line, **fields).status)

    def get(self, name: str, limit: int = 1000, offset: int = 0) -> bytes:
        answer = self.send("GET", N=name, O=str(offset), M=str(limit))
        assert answer.status == "0", f"GET {name} failed: {answer}"
        return bytes.fromhex(answer.fields["X"])[: int(answer.fields["T"])]

    def number(self, name: str) -> int | None:
        answer = self.send("GETN", N=name)
        return int(answer.fields["V"]) if answer.status == "0" else None


class ImsWireDriver:
    """Opaque-box driver sending DL/I wire requests to a real :class:`ImsTask`."""

    def __init__(
        self,
        run: ImsRun,
        *,
        program: str = "IMSPGM",
        using: tuple[str, ...] = (),
        journal: CicsJournal | None = None,
    ) -> None:
        self.journal = journal if journal is not None else CicsJournal()
        self.task = ImsTask(run, program, self.journal, using=using)
        self.seq = 0
        resp = self._send("TASK")
        assert resp.status == "0", f"IMS TASK init failed: {resp}"

    def _send(self, key: str, **fields: str) -> BrokerResponse:
        self.seq += 1
        return self.task.handle(BrokerRequest(self.seq, "CICS", key, fields))

    def call(
        self,
        *args: tuple[str, bytes | int],
        interface: str = "CBLTDLI",
        line: str = "20",
    ) -> tuple[int, dict[str, bytes]]:
        fields: dict[str, str] = {
            "LINE": line,
            "IFACE": interface,
            "ARGS": str(len(args)),
        }
        for idx, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                self._send("PUT", N=f"A{idx}", V=str(data))
            else:
                self._send("PUT", N=f"A{idx}", X=data.hex())
                fields[f"A{idx}@"] = name
        response = self._send("DLI", **fields)
        returned: dict[str, bytes] = {}
        for idx, (name, data) in enumerate(args, 1):
            if isinstance(data, int):
                continue
            answer = self._send("GET", N=f"A{idx}", O="0", M=str(len(data)))
            if answer.status == "0":
                returned[name] = bytes.fromhex(answer.fields["X"])[
                    : int(answer.fields["T"])
                ]
        return int(response.status), returned

    @staticmethod
    def pcb_status(returned: dict[str, bytes], pcb_name: str) -> str:
        return returned[pcb_name][10:12].decode("ascii")


@contextmanager
def local_http_server(
    handler_cls: type[BaseHTTPRequestHandler],
    *,
    reports_root: Path | None = None,
) -> Iterator[tuple[ThreadingHTTPServer, int]]:
    """Run an ephemeral ``127.0.0.1:0`` ``ThreadingHTTPServer`` with clean teardown."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    if reports_root is not None:
        httpd.reports_root = reports_root  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd, int(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def call_mcp_stdio(
    root: Path,
    requests: list[dict[str, Any]],
    *,
    extra_args: list[str] | None = None,
    timeout: float = 90.0,
) -> list[dict[str, Any]]:
    """Send JSON-RPC messages to ``python -m lucille mcp`` over real stdio pipes."""
    cmd = [
        sys.executable,
        "-m",
        "lucille",
        "mcp",
        "--root",
        str(root),
        "--tools",
        "none",
        *(extra_args or []),
    ]
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    payload = "".join(json.dumps(req) + "\n" for req in requests)
    proc = subprocess.run(
        cmd,
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        cwd=root,
    )
    assert proc.returncode == 0, f"lu mcp exited {proc.returncode}: {proc.stderr}"
    responses: list[dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        responses.append(json.loads(line))
    return responses


def make_fake_gnucobol_home(
    root: Path,
    *,
    version_text: str = "cobc (GnuCOBOL) 3.2.0.0",
    cobc_script: str | None = None,
    gcov_script: str | None = None,
    log_path: Path | None = None,
) -> Path:
    """Create a POSIX fake ``LUCILLE_MOCK_GNUCOBOL_HOME`` with executable ``cobc``/``gcov``."""
    home = root / "fake-gnucobol"
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log_line = f'printf "%s\\n" "$*" >> "{log_path}"\n' if log_path is not None else ""

    if cobc_script is None:
        cobc_script = (
            "#!/bin/sh\n"
            f"{log_line}"
            'if [ "$1" = "--version" ]; then\n'
            f'  printf "%s\\n" "{version_text}"\n'
            "  exit 0\n"
            "fi\n"
            "out=''\n"
            "while [ $# -gt 0 ]; do\n"
            '  if [ "$1" = "-o" ]; then\n'
            "    shift\n"
            '    out="$1"\n'
            "  fi\n"
            "  shift\n"
            "done\n"
            'if [ -n "$out" ]; then\n'
            '  printf "#!/bin/sh\\necho FAKE_BIN_OK\\n" > "$out"\n'
            '  chmod +x "$out"\n'
            "fi\n"
            "exit 0\n"
        )
    cobc_path = bin_dir / "cobc"
    cobc_path.write_text(cobc_script, encoding="utf-8")
    cobc_path.chmod(
        cobc_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )

    if gcov_script is None:
        gcov_script = "#!/bin/sh\nexit 0\n"
    gcov_path = bin_dir / "gcov"
    gcov_path.write_text(gcov_script, encoding="utf-8")
    gcov_path.chmod(
        gcov_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )

    return home
