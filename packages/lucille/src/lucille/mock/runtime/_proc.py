"""Child processes for the toolchains: run one with its output capped,
and make sure none outlives lu mock.

Both toolchains use these (the native one runs cobc and the test binary
directly; the Docker one runs `docker exec`), so they live here rather
than in either: `docker_toolchain` and `native_toolchain` each import
this module and not each other's internals."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from lucille.core.interrupt import Stopped
from lucille.core.paths import windows_system_program

#: Environment variable names a child `lu mock` process never inherits:
#: runner and service credentials (an API key, a token, a password) that
#: a COBOL run has no use for and a suite's own code could print.
SENSITIVE_ENV_RE = re.compile(
    r"(?:^RUNNER_|^LEGACYLENS_|TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY"
    r"|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL)",
    re.IGNORECASE,
)


def scrubbed_env(**extra: str) -> dict[str, str]:
    """This process's environment without the variables
    `SENSITIVE_ENV_RE` names, plus *extra*: the environment of a child
    `lu mock` process."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not SENSITIVE_ENV_RE.search(key)
    }
    env.update(extra)
    return env


#: Seconds `kill_tree` gives `taskkill /T` before killing the process alone.
_TASKKILL_TIMEOUT = 10

#: Bytes of a test binary's stdout kept as printed. Past it only the
#: lines holding a `__LUCILLE__` marker are kept, up to
#: `MARKER_CAPTURE_BYTES` more: a case looping over a DISPLAY until the
#: timeout printed ~160 MB in 5 seconds, which `communicate` held several
#: times over (730 MB of memory; a GB of output by the default 30-second
#: timeout, enough to take the runner down), 2026-11-05.
STDOUT_CAPTURE_BYTES = 64 * 1024 * 1024
MARKER_CAPTURE_BYTES = 16 * 1024 * 1024
#: Bytes of multi-line FAIL/RECORD value continuations kept past the stdout
#: cap, tracked separately from `MARKER_CAPTURE_BYTES` so a long continuation
#: cannot exhaust the control-marker budget and drop `VALUE-END`, `CASE END`,
#: or `SUMMARY`.
CONTINUATION_CAPTURE_BYTES = 16 * 1024 * 1024
#: Bytes of stderr kept (a DISPLAY UPON SYSERR loop); the rest is dropped.
STDERR_CAPTURE_BYTES = 4 * 1024 * 1024
_MARKER = b"__LUCILLE__ "
_CHUNK = 64 * 1024


def _is_value_marker(marker_line: bytes) -> bool:
    """True for a FAIL or RECORD marker that may be followed by raw-value
    continuation lines up to `__LUCILLE__ VALUE-END`."""
    if marker_line.startswith(b"__LUCILLE__ RECORD "):
        return True
    return marker_line.startswith(b"__LUCILLE__ CASE ") and b" FAIL: " in marker_line


class _CappedStdout:
    """A test binary's stdout as `parse_stdout` needs it, in bounded
    memory: everything up to `limit` bytes, then only the marker lines
    (and multi-line FAIL/RECORD continuations up to VALUE-END, under a
    separate `continuation_limit` budget)."""

    def __init__(
        self,
        limit: int,
        marker_limit: int,
        continuation_limit: int | None = None,
    ) -> None:
        self.limit = limit
        self.marker_limit = marker_limit
        self.continuation_limit = (
            marker_limit if continuation_limit is None else continuation_limit
        )
        self.kept = bytearray()
        self.markers_kept = 0
        self.continuations_kept = 0
        self.dropped = 0
        self._partial = b""
        self._overflowing = False
        self._in_value = False
        self._boundary_prefix = b""

    def _enter_overflow(self) -> None:
        """Transition from verbatim capture to overflow mode, remembering any
        incomplete line at the end of `self.kept` so a `__LUCILLE__ ` marker
        split across the cap boundary is still recognized, and initializing
        `_in_value` if the cap fell inside a multi-line FAIL/RECORD value."""
        self._overflowing = True
        search_end = len(self.kept)
        if self.kept and not self.kept.endswith(b"\n"):
            last_nl = self.kept.rfind(b"\n")
            tail_start = max(last_nl + 1, len(self.kept) - _CHUNK)
            self._boundary_prefix = bytes(self.kept[tail_start:])
            search_end = tail_start
        last_marker = self.kept.rfind(_MARKER, 0, search_end)
        if last_marker >= 0:
            # Classify the FIRST marker on that physical line to match
            # `parse_stdout`: a RECORD/FAIL value may itself contain an
            # embedded `__LUCILLE__ ` literal.
            line_start = self.kept.rfind(b"\n", 0, last_marker) + 1
            first_marker = self.kept.find(_MARKER, line_start, search_end)
            end_nl = self.kept.find(b"\n", first_marker, search_end)
            marker_line = bytes(
                self.kept[first_marker:end_nl]
                if end_nl >= 0
                else self.kept[first_marker:search_end]
            )
            self._in_value = _is_value_marker(marker_line)

    def feed(self, chunk: bytes) -> None:
        if not self._overflowing:
            if len(self.kept) + len(chunk) <= self.limit:
                self.kept += chunk
                return
            room = self.limit - len(self.kept)
            if room > 0:
                self.kept += chunk[:room]
                chunk = chunk[room:]
            self._enter_overflow()
        data = self._partial + chunk
        lines = data.split(b"\n")
        self._partial = lines.pop()
        for line in lines:
            self._overflow_line(line + b"\n")
        if len(self._partial) > _CHUNK:
            # A "line" that never ends: no marker is that long.
            self.dropped += len(self._partial)
            self._partial = self._partial[-len(_MARKER) :]
            self.dropped -= len(self._partial)

    def _overflow_line(self, line: bytes) -> None:
        full_line = line
        if self._boundary_prefix:
            full_line = self._boundary_prefix + line
            self._boundary_prefix = b""
        marker_at = full_line.find(_MARKER)
        if marker_at >= 0:
            marker_part = full_line[marker_at:]
            self._in_value = (
                False
                if marker_part.startswith(b"__LUCILLE__ VALUE-END")
                else _is_value_marker(marker_part)
            )
            if self.markers_kept + len(line) <= self.marker_limit:
                self.kept += line
                self.markers_kept += len(line)
            else:
                self.dropped += len(line)
        elif self._in_value:
            if self.continuations_kept + len(line) <= self.continuation_limit:
                self.kept += line
                self.continuations_kept += len(line)
            else:
                self.dropped += len(line)
        else:
            self.dropped += len(line)

    def result(self) -> bytes:
        if self._partial:
            self._overflow_line(self._partial)
            self._partial = b""
        return bytes(self.kept)


def _drain(stream: object, sink: object) -> None:
    """Read `stream` to its end in chunks, handing each to `sink`.

    `read1` hands over what is there; `read(n)` waits for n bytes, so the
    last partial chunk would be lost when a timeout leaves the pipe open."""
    read = getattr(stream, "read1", None) or stream.read  # type: ignore[attr-defined]
    while True:
        chunk = read(_CHUNK)
        if not chunk:
            return
        sink(chunk)  # type: ignore[operator]


#: Seconds between two looks at the size of `_run_capped`'s `file_cap` file.
_FILE_POLL_SECONDS = 0.1


class FileCapReached(Exception):
    """`_run_capped`'s `file_cap` file grew past its limit, so the binary's
    tree was killed. Carries what `_run_capped` would have returned."""

    def __init__(
        self, returncode: int, stdout: bytes, stderr: bytes, not_kept: int
    ) -> None:
        super().__init__(f"file cap reached (exit {returncode})")
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.not_kept = not_kept


def _wait(
    proc: subprocess.Popen[Any], timeout: float, file_cap: tuple[Path, int] | None
) -> bool:
    """Wait for `proc` up to `timeout` (`subprocess.TimeoutExpired` past
    it). With `file_cap` (path, limit), also kill its tree once the file
    holds `limit` bytes and return True."""
    if file_cap is None:
        proc.wait(timeout=timeout)
        return False
    path, limit = file_cap
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        try:
            proc.wait(timeout=max(0.0, min(_FILE_POLL_SECONDS, left)))
            return False
        except subprocess.TimeoutExpired:
            if left <= 0:
                raise subprocess.TimeoutExpired(proc.args, timeout) from None
        try:
            size = path.stat().st_size
        except OSError:
            continue  # not written yet
        if size >= limit:
            kill_tree(proc)
            proc.wait()
            return True


def _session_kwargs() -> dict[str, Any]:
    """Platform-specific Popen kwargs putting a child in its own process tree."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _run_capped(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    file_cap: tuple[Path, int] | None = None,
) -> tuple[int, bytes, bytes, int]:
    """Run a test binary like `_run` (own session, whole tree killed on
    timeout, `subprocess.TimeoutExpired` raised with what it printed) with
    its output read through `_CappedStdout`. Returns (exit code, stdout,
    stderr, stdout bytes not kept). The timeout also bounds the reads: a
    child the binary left running with its stdout counts as the binary
    still running.

    `file_cap` (path, limit): a file the binary writes that may not grow
    past `limit` bytes. Once it does, the tree is killed and
    `FileCapReached` raised (the native toolchain's trace on Windows, where
    no FIFO can cap it as it is written: a disk-safety limit)."""
    kwargs = _session_kwargs()
    stdout = _CappedStdout(
        STDOUT_CAPTURE_BYTES, MARKER_CAPTURE_BYTES, CONTINUATION_CAPTURE_BYTES
    )
    stderr = bytearray()

    def keep_stderr(chunk: bytes) -> None:
        room = STDERR_CAPTURE_BYTES - len(stderr)
        if room > 0:
            stderr.extend(chunk[:room])

    with subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **kwargs,
    ) as proc:
        _ACTIVE.add(proc)
        readers = [
            threading.Thread(target=_drain, args=(proc.stdout, stdout.feed)),
            threading.Thread(target=_drain, args=(proc.stderr, keep_stderr)),
        ]
        for reader in readers:
            reader.daemon = True
            reader.start()
        deadline = time.monotonic() + timeout
        try:
            try:
                capped = _wait(proc, timeout, file_cap)
                # A background child (`CALL "SYSTEM" USING "cmd &"`) holds the
                # pipes open after the binary exits: the timeout covers it too.
                for reader in readers:
                    reader.join(timeout=max(0.0, deadline - time.monotonic()))
                if any(reader.is_alive() for reader in readers):
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if capped:
                    raise FileCapReached(
                        proc.returncode, stdout.result(), bytes(stderr), stdout.dropped
                    )
            except subprocess.TimeoutExpired:
                _abandon(proc, readers)
                expired = subprocess.TimeoutExpired(
                    cmd, timeout, output=stdout.result(), stderr=bytes(stderr)
                )
                expired.not_kept = stdout.dropped  # type: ignore[attr-defined]
                raise expired from None
            except (KeyboardInterrupt, SystemExit):
                # as in `_run`: the binary's own session never sees Ctrl+C
                _abandon(proc, readers)
                raise
        finally:
            _ACTIVE.discard(proc)
        return proc.returncode, stdout.result(), bytes(stderr), stdout.dropped


def _abandon(proc: subprocess.Popen[Any], readers: list[threading.Thread]) -> None:
    """Kill *proc*'s tree and give its readers a few seconds to drain. A
    reader still blocked means a child survived kill_tree (on Windows
    taskkill /T cannot reach it once the binary is gone): closing the pipe
    it reads would wait for that child, so both pipes are left to the daemon
    readers and the `Popen` context exit does not close them."""
    kill_tree(proc)
    proc.wait()
    for reader in readers:
        reader.join(timeout=5)
    if any(reader.is_alive() for reader in readers):
        proc.stdout = proc.stderr = None


def _not_kept_note(dropped: int) -> str:
    if not dropped:
        return ""
    return (
        f"lu mock: the binary printed {dropped} more bytes of output than "
        f"the {STDOUT_CAPTURE_BYTES // (1024 * 1024)} MiB kept; past that "
        f"only the test driver's own lines were kept\n"
    )


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    text: bool,
    stdin: int | None = subprocess.DEVNULL,
) -> subprocess.CompletedProcess[Any]:
    """`subprocess.run` that kills the child's whole process group on
    timeout, so a test binary that forked (`CALL "SYSTEM"`) leaves no
    orphan behind -- the job `timeout -k` does inside the container."""
    kwargs = _session_kwargs()
    if text:
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        **kwargs,
    ) as proc:
        _ACTIVE.add(proc)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(
                cmd, timeout, output=stdout, stderr=stderr
            ) from None
        except (KeyboardInterrupt, SystemExit):
            # Ctrl+C reaches only lu's own process group: the child runs in
            # its own session, so it would keep running after lu is gone.
            kill_tree(proc)
            raise
        finally:
            _ACTIVE.discard(proc)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


#: The cobc / test binary children running now. Each runs in its own
#: session (so a timeout can kill its whole tree), which also means a
#: SIGTERM or SIGKILL sent to lu mock never reaches them: when the
#: oracle runner timed a suite out, HUGE01's cobc and gcc kept running for
#: 20 minutes with 9 GB of memory (stress test 2026-11-02).
_ACTIVE: set[subprocess.Popen[Any]] = set()


def kill_active_children() -> None:
    """Kill the process tree of every cobc / test binary running now."""
    for proc in list(_ACTIVE):
        if proc.poll() is None:
            kill_tree(proc)


def install_termination_handler() -> None:
    """On SIGTERM (or SIGHUP), kill the running children's trees and exit
    143: the oracle runner terminates a suite that overran its timeout
    this way. Only for the real command line (`lu mock`, `python -m
    lu mock`), never a library caller's process."""
    if sys.platform == "win32":
        return

    def terminate(signum: int, _frame: object) -> None:
        kill_active_children()
        raise Stopped(signum)

    for signum in (signal.SIGTERM, signal.SIGHUP):
        try:
            signal.signal(signum, terminate)
        except ValueError:  # not the main thread
            return


def prepare_process() -> None:
    """`lucille.mock.api.prepare_process`: the termination handler, and the
    move of the old state directories armed for the first use of the state directory."""
    from lucille.mock._state import arm_migration

    install_termination_handler()
    arm_migration()


def kill_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill `proc` and every process under it: `taskkill /T` on Windows
    (where a plain kill leaves grandchildren running), its process group
    elsewhere (the caller started it with `start_new_session`)."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                [windows_system_program("taskkill"), "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
                timeout=_TASKKILL_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        # Whatever taskkill managed (missing, denied, stuck), the process
        # itself must die: callers wait on it without a timeout.
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


#: How long a child `lu mock` gets, after it is asked to stop, to kill its
#: own cobc and test binary and remove its sandbox before its tree is killed.
CHILD_GRACE_SECONDS = 10.0


def stop_child(proc: subprocess.Popen[Any], grace: float = CHILD_GRACE_SECONDS) -> None:
    """Stop a child `lu mock` (started in its own session or process group)
    the way it can clean up after: SIGTERM to it (CTRL_BREAK on Windows),
    which makes it kill the cobc / test binary it runs and remove its
    sandbox; after *grace* seconds, its whole tree is killed. A plain
    `subprocess.run` SIGKILLs it on a timeout or an exception, leaving its
    test binary running forever and its sandbox on disk."""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        else:
            proc.send_signal(signal.SIGTERM)
    except (OSError, ValueError):
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        proc.wait()


def run_child(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    grace: float = CHILD_GRACE_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """`subprocess.run(argv, capture_output=True, text=True)` for a child
    `lu mock`, that stops it with `stop_child` (so it cleans up) on a
    timeout, Ctrl+C or a stop signal instead of SIGKILLing it.
    `subprocess.TimeoutExpired` is raised on a timeout, as `run` does."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    with subprocess.Popen(  # noqa: S603 -- argv list, no shell
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        **kwargs,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_child(proc, grace)
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(
                argv, timeout or 0, output=stdout, stderr=stderr
            ) from None
        except (KeyboardInterrupt, SystemExit):
            # its own session never sees the Ctrl+C or the signal lu got
            stop_child(proc, grace)
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
