"""What the platform under test can express, for tests whose setup needs
it: two names differing only in case, a symbolic link, a child whose
stdout reader is gone, or whether a process is still alive."""

from __future__ import annotations

import functools
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest


def _case_sensitive_fs() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a").touch()
        return not (Path(tmp) / "A").exists()


#: False on Windows and on macOS's default APFS volumes: ``FOO`` and ``foo``
#: are one file there.
CASE_SENSITIVE_FS = _case_sensitive_fs()

#: For a test whose setup creates two files or directories whose names
#: differ only in case. Such a setup cannot exist on a case-insensitive
#: filesystem (the second write lands in the first file); the behaviour the
#: test pins is checked there by the tests around it.
needs_case_sensitive_fs = pytest.mark.skipif(
    not CASE_SENSITIVE_FS,
    reason="the setup needs two names that differ only in case",
)


def symlink(link: Path, target: Path | str) -> None:
    """``link.symlink_to(target)``, or skip the test when the OS refuses.

    Windows grants symbolic links only with Developer Mode or an elevated
    shell (``WinError 1314``). A directory falls back to a junction there,
    which needs no privilege and which ``resolve()`` follows the same way.
    """
    try:
        link.symlink_to(target)
    except OSError as exc:
        if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
            raise
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = link.parent / target_path
        if target_path.is_dir():
            import _winapi

            _winapi.CreateJunction(os.fspath(target_path), os.fspath(link))
            return
        pytest.skip("Windows refused a symbolic link (enable Developer Mode)")


_CREATE_SUSPENDED = 0x00000004

#: The name of ``run_with_stdout_closed``'s stderr reader thread.
STDERR_READER = "run_with_stdout_closed stderr reader"


@functools.cache
def _win32() -> tuple[Any, Any]:
    """kernel32 and ntdll, with the signatures the Job object calls need.

    Private ``WinDLL`` instances, so setting ``argtypes`` here cannot clash
    with anyone else's use of ``ctypes.windll``.
    """
    import ctypes
    from ctypes import wintypes as w

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "OpenProcess": (w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
        "CreateJobObjectW": (w.HANDLE, [w.LPVOID, w.LPCWSTR]),
        "SetInformationJobObject": (
            w.BOOL,
            [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD],
        ),
        "AssignProcessToJobObject": (w.BOOL, [w.HANDLE, w.HANDLE]),
        "QueryInformationJobObject": (
            w.BOOL,
            [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPDWORD],
        ),
        "TerminateJobObject": (w.BOOL, [w.HANDLE, w.UINT]),
        "WaitForSingleObject": (w.DWORD, [w.HANDLE, w.DWORD]),
        "CloseHandle": (w.BOOL, [w.HANDLE]),
    }
    for name, (restype, argtypes) in signatures.items():
        fn = getattr(k32, name)
        fn.restype = restype
        fn.argtypes = argtypes
    ntdll.NtResumeProcess.restype = ctypes.c_long  # NTSTATUS
    ntdll.NtResumeProcess.argtypes = [w.HANDLE]
    return k32, ntdll


def _win_check(ok: Any) -> Any:
    import ctypes

    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    return ok


def _win_job_for(pid: int) -> int:
    """Put the suspended process ``pid`` in a new Job object, then resume it.

    The job kills every process in it when its last handle closes
    (``KILL_ON_JOB_CLOSE``), so the tree also dies with this interpreter.
    Returns the job handle.
    """
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", w.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", w.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", w.DWORD),
            ("SchedulingClass", w.DWORD),
        ]

    class Extended(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", ctypes.c_uint64 * 6),  # IO_COUNTERS
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32, ntdll = _win32()
    job: int = _win_check(k32.CreateJobObjectW(None, None))
    try:
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        extended_limit_information = 9
        _win_check(
            k32.SetInformationJobObject(
                job,
                extended_limit_information,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
        )
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_SUSPEND_RESUME
        access = 0x0100 | 0x0001 | 0x0800
        handle = _win_check(k32.OpenProcess(access, False, pid))
        try:
            _win_check(k32.AssignProcessToJobObject(job, handle))
            # Not ResumeThread: Popen closes the primary thread's handle
            # (hThread) before returning, so only the process is left to
            # resume. NtResumeProcess is undocumented but stable since XP.
            status = ntdll.NtResumeProcess(handle)
            if status < 0:
                raise OSError(f"NtResumeProcess: NTSTATUS {status & 0xFFFFFFFF:#010x}")
        finally:
            k32.CloseHandle(handle)
    except BaseException:
        k32.CloseHandle(job)
        raise
    return job


def _win_job_pids(job: int, room: int = 64) -> list[int]:
    """The PIDs of the processes still running in ``job``, or [] if the OS
    will not say.

    A buffer too small for the job fails with ``ERROR_MORE_DATA`` but still
    reports how many processes there are, so the query retries with room
    for them (the count can grow between calls, hence the few attempts).
    ``room`` is the first buffer's capacity.
    """
    import ctypes
    from ctypes import wintypes as w

    k32, _ = _win32()
    basic_process_id_list = 3
    error_more_data = 234
    for _ in range(4):

        class PidList(ctypes.Structure):  # JOBOBJECT_BASIC_PROCESS_ID_LIST
            _fields_ = [
                ("NumberOfAssignedProcesses", w.DWORD),
                ("NumberOfProcessIdsInList", w.DWORD),
                ("ProcessIdList", ctypes.c_size_t * room),
            ]

        pids = PidList()
        if k32.QueryInformationJobObject(
            job, basic_process_id_list, ctypes.byref(pids), ctypes.sizeof(pids), None
        ):
            listed = pids.ProcessIdList[: pids.NumberOfProcessIdsInList]
            return [int(pid) for pid in listed]
        if ctypes.get_last_error() != error_more_data:
            return []
        room = max(2 * room, int(pids.NumberOfAssignedProcesses) + 16)
    return []


class _Tree:
    """A child process and every descendant it starts, killable as one.

    POSIX: the child leads its own session (``start_new_session``), so one
    ``killpg`` reaches every descendant still in its process group, even
    after the child itself has exited and been reaped. A descendant that
    calls ``setsid`` leaves the group and escapes.

    Windows: the child starts suspended, joins a Job object and only then
    resumes, so every descendant is in the job from birth. Jobs nest, and a
    process breaking away from an inner job (the venv launcher's job lets
    the real interpreter's children go silently) stays in every outer job
    that does not allow breakaway, so this one keeps it.
    ``TerminateJobObject`` kills the whole tree even after the child has
    exited, which ``taskkill /T`` cannot: it walks down from a live parent.

    The two differ after a clean run: ``close()`` releases the job, and
    ``KILL_ON_JOB_CLOSE`` then kills any descendant still running, even one
    that let go of stderr on purpose to outlive the child. POSIX leaves such
    a descendant running; only ``kill()`` signals the group. No caller
    starts one that should survive, so Windows is merely the stricter.
    """

    def __init__(self, cmd: Sequence[str], env: Mapping[str, str] | None) -> None:
        self._job: int | None = None
        if sys.platform != "win32":
            self.proc = subprocess.Popen(
                list(cmd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
            return
        # Popen sits inside the try, so a Ctrl-C landing just after it
        # returns kills the suspended child instead of stranding it in no
        # job of ours. The only gap left is inside Popen itself.
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                list(cmd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=_CREATE_SUSPENDED,
            )
            self.proc = proc
            self._job = _win_job_for(proc.pid)
        except BaseException:
            if proc is not None:
                proc.kill()
                proc.wait()
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()
            raise

    def pids(self) -> list[int]:
        """The tree's live PIDs where the OS lists them (Windows), else []."""
        return [] if self._job is None else _win_job_pids(self._job)

    def _signal(self) -> None:
        """Kill every process in the tree. May raise ``OSError``."""
        if self._job is not None:
            _win_check(_win32()[0].TerminateJobObject(self._job, 1))
        else:
            os.killpg(self.proc.pid, signal.SIGKILL)

    def kill(self) -> None:
        """Kill the tree, then reap the child.

        Raises nothing from the kill itself: the reap always runs, and the
        exception the caller is handling stays the one that propagates.
        """
        try:
            self._signal()
        except OSError:
            # ProcessLookupError: the group is already gone. PermissionError:
            # macOS refuses killpg on a group of zombies (EPERM).
            pass
        finally:
            self.proc.kill()  # in case the tree kill missed it
            self.proc.wait()

    def close(self) -> None:
        """Release the job; ``KILL_ON_JOB_CLOSE`` takes any straggler with it.

        Windows only, and on every path, a clean run included: a POSIX
        descendant still running after a clean run is left alone.
        """
        if self._job is not None:
            _win32()[0].CloseHandle(self._job)
            self._job = None


def run_with_stdout_closed(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = 120,
    drain_timeout: float = 10,
) -> tuple[int, str]:
    """Run ``cmd`` with its stdout reader closed before anything is written.

    Returns the exit code and stderr. ``communicate()`` is not used: on
    Windows it starts a reader thread on the closed stdout (a ``ValueError``
    in that thread), and with stdout dropped it reads stderr without
    honouring ``timeout``.

    Every wait is bounded. A child still running at ``timeout`` (or when
    anything, ``KeyboardInterrupt`` included, interrupts the wait) is killed
    with its descendants and reaped before the exception propagates. stderr
    must reach EOF within ``drain_timeout`` seconds of the child's exit; if
    a descendant still holds it then, the whole tree is killed (see
    ``_Tree``) and the call fails, naming the PIDs still in the tree where
    the OS can list them and saying whether the kill closed it. An exception in the
    stderr reader is raised here, not lost with its thread.
    """
    tree = _Tree(cmd, env)
    try:
        return _run(tree, cmd, timeout, drain_timeout)
    finally:
        tree.close()


def _run(
    tree: _Tree, cmd: Sequence[str], timeout: float, drain_timeout: float
) -> tuple[int, str]:
    proc = tree.proc
    assert proc.stdout is not None and proc.stderr is not None
    proc.stdout.close()  # the reader is gone
    stderr = proc.stderr
    chunks: list[bytes] = []
    errors: list[BaseException] = []

    def drain() -> None:
        try:
            chunks.append(stderr.read())
        except BaseException as exc:  # handed to the caller below
            errors.append(exc)

    # A daemon: a reader stuck on a pipe some stray process holds open must
    # not keep the interpreter alive.
    reader = threading.Thread(target=drain, name=STDERR_READER, daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout=timeout)
    except BaseException as exc:
        tree.kill()
        reader.join(drain_timeout)
        if reader.is_alive():
            exc.add_note(f"stderr still open {drain_timeout} s after the kill")
        else:
            stderr.close()
        raise
    reader.join(drain_timeout)
    if reader.is_alive():
        running = tree.pids()
        tree.kill()
        reader.join(drain_timeout)
        closed = not reader.is_alive()
        if closed:
            stderr.close()
        pytest.fail(_held_open(cmd, code, drain_timeout, running, closed))
    stderr.close()
    if errors:
        raise errors[0]
    return code, b"".join(chunks).decode(errors="replace")


def _held_open(
    cmd: Sequence[str],
    code: int,
    drain_timeout: float,
    running: list[int],
    closed: bool,
) -> str:
    """Why stderr did not reach EOF, and what killing the tree did about it.

    ``running`` lists every process still in the tree (Windows), not only
    the ones holding stderr: the OS does not say which process holds which
    handle (under the venv launcher, the launcher and the interpreter are
    both listed).
    """
    if running:
        pids = "PIDs" if len(running) > 1 else "PID"
        who = f"Still running in the tree: {pids} " + ", ".join(map(str, running))
    else:
        who = "A descendant still held it"
    head = (
        f"{list(cmd)!r} exited {code}, but its stderr was still open"
        f" {drain_timeout} s later. {who}."
    )
    if closed:
        return f"{head} The process tree was killed, which closed it."
    return (
        f"{head} The process tree was killed, but stderr was still open"
        f" {drain_timeout} s after that: its holder had left the tree (on"
        " POSIX, by setsid) and is still running, as is the stderr reader."
    )


def alive(pid: int) -> bool:
    """Whether ``pid`` still runs, for a test checking that a kill reached it.

    Not ``os.kill(pid, 0)`` on Windows: there it *terminates* the process
    (``TerminateProcess``), which would make a leaked process look killed.
    """
    if sys.platform == "win32":
        k32, _ = _win32()
        handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False  # gone (or its PID already reused by a stranger)
        try:
            return bool(k32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            k32.CloseHandle(handle)
    # A killed orphan is reparented to PID 1. Where PID 1 does not reap
    # (pytest itself in a container started without --init, or a subreaper
    # that never waits), it stays a zombie for good, and kill(pid, 0) still
    # finds a zombie. It is dead all the same: count state Z as gone.
    try:
        # Bytes: a stranger reusing the PID may have a non-UTF-8 comm.
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except FileNotFoundError:
        if Path("/proc/self/stat").exists():
            return False  # /proc works, and pid is not in it
    except OSError:
        pass
    else:
        # "pid (comm) state ...": comm may hold spaces and parentheses.
        return stat.rpartition(b")")[2].split()[0] != b"Z"
    # No /proc (macOS, where launchd reaps orphans): ask the kernel.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, owned by another user
    return True


def gone_within(pid: int, seconds: float) -> bool:
    """Whether ``pid`` stops running (see ``alive``) within ``seconds``."""
    deadline = time.monotonic() + seconds
    while alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True
