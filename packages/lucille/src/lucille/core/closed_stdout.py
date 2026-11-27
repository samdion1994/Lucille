"""A closed stdout (``lucille ... | head``) ends a command quietly.

The reader going away raises :class:`BrokenPipeError` on POSIX, and
``OSError(EINVAL)`` with no file name (or ``BrokenPipeError``) on Windows. A
command's output is buffered, so the error often appears only at the final
flush: :func:`guard` flushes inside its ``try`` so that flush is covered,
points stdout at the null device so the interpreter's own exit flush cannot
raise again, and exits with 141 (128 + SIGPIPE, what a shell reports for
``yes | head``).

Only *stdout's* reader counts. A pipe error from the guard's own flush of
``sys.stdout`` is stdout's by construction. One raised inside the command may
come from any pipe (a child process's stdin, another file descriptor), or on
Windows from anything that reports EINVAL, so it counts only when a read-only
probe of stdout confirms its reader is gone: ``poll()`` reporting
POLLERR/POLLHUP on POSIX, the pipe's state (``NtQueryInformationFile``) on
Windows. Anything else propagates.

When the probe cannot tell (a Windows pipe opened without
FILE_READ_ATTRIBUTES, no ``ctypes``, no ``select.poll``), the error
propagates too: a wrong 141 would hide a real failure (a child's stdin, another
pipe) behind the exit code most shells ignore on the left of a pipeline, while
a wrong traceback only adds noise to an already truncated ``| head``. The same
goes for a socket whose peer only did ``shutdown(SHUT_RD)``: ``poll()`` reports
it alive. These cases matter only when the output buffer was already drained;
the guard's own final flush needs no probe.

``ctypes`` is imported only when a Windows pipe is probed: it costs tens of
milliseconds at every start, and some Python builds lack it.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import functools
import importlib
import os
import stat
import sys
from collections.abc import Callable, Iterator
from typing import Any, NoReturn, TypeVar

__all__ = ["READER_GONE", "guard", "reader_went_away"]

#: The exit code: 128 + SIGPIPE.
READER_GONE = 141

_T = TypeVar("_T")

# NtQueryInformationFile: FilePipeLocalInformation, its NamedPipeState field
# (the 9th ULONG), and the states that mean the other end is gone.
_FILE_PIPE_LOCAL_INFORMATION = 24
_PIPE_STATE_FIELD = 8
_PIPE_GONE_STATES = (1, 4)  # FILE_PIPE_DISCONNECTED_STATE, FILE_PIPE_CLOSING_STATE


class _StdoutGone(Exception):
    """The guard's own flush of stdout hit a closed reader."""


def _on_windows() -> bool:
    # A call, not an inline test: mypy treats sys.platform as fixed and
    # would call the Windows branch unreachable.
    return sys.platform == "win32"


def _pipe_error(exc: OSError) -> bool:
    """*exc* is what a write to a pipe with no reader raises."""
    if isinstance(exc, BrokenPipeError):
        return True
    # A path's EINVAL (a bad file name) carries the name; a write does not.
    return _on_windows() and exc.errno == errno.EINVAL and exc.filename is None


@functools.lru_cache(maxsize=1)
def _nt_query_information_file() -> Any:
    """``ntdll.NtQueryInformationFile`` with its prototype declared. Imports
    ctypes, so only the Windows probe calls it."""
    import ctypes

    # Typed Any: WinDLL exists only in the Windows stubs, and mypy
    # (warn_unreachable) must pass on every OS.
    windows_ctypes: Any = ctypes
    query = windows_ctypes.WinDLL("ntdll").NtQueryInformationFile
    query.argtypes = (
        ctypes.c_void_p,  # FileHandle (HANDLE)
        ctypes.c_void_p,  # IoStatusBlock (PIO_STATUS_BLOCK)
        ctypes.c_void_p,  # FileInformation (PVOID)
        ctypes.c_ulong,  # Length (ULONG)
        ctypes.c_int,  # FileInformationClass (enum)
    )
    query.restype = ctypes.c_long  # NTSTATUS
    return query


def _windows_pipe_closed(fd: int) -> bool | None:
    """The Windows pipe behind *fd* has lost its reader: True, False, or None
    when its state cannot be read (no ctypes, ACCESS_DENIED). Reads the pipe's
    state and never writes, so it cannot block on a full pipe or emit
    anything."""
    try:
        import ctypes

        query = _nt_query_information_file()
        # Typed Any: get_osfhandle exists only in the Windows stubs.
        msvcrt: Any = importlib.import_module("msvcrt")
    except (ImportError, OSError, AttributeError):
        return None
    handle = msvcrt.get_osfhandle(fd)
    info = (ctypes.c_ulong * 10)()
    status_block = (ctypes.c_void_p * 2)()
    status = query(
        handle,
        ctypes.byref(status_block),
        ctypes.byref(info),
        ctypes.sizeof(info),
        _FILE_PIPE_LOCAL_INFORMATION,
    )
    if status != 0:
        return None
    return info[_PIPE_STATE_FIELD] in _PIPE_GONE_STATES


def _posix_pipe_closed(fd: int) -> bool | None:
    """The pipe or socket behind *fd* has lost its reader: ``poll()`` reports
    POLLERR (Linux) or POLLHUP (macOS, a socket). None without ``poll``."""
    import select

    poll = getattr(select, "poll", None)
    if poll is None:
        return None
    poller = poll()
    poller.register(fd, select.POLLOUT)
    return any(
        events & (select.POLLERR | select.POLLHUP) for _, events in poller.poll(0)
    )


def _pipe_closed(fd: int) -> bool | None:
    """*fd* is a pipe (or, on POSIX, a socket) whose reader is gone: True,
    False, or None when the OS cannot say. A file, a terminal or the null
    device never is (False)."""
    try:
        mode = os.fstat(fd).st_mode
        if _on_windows():
            return _windows_pipe_closed(fd) if stat.S_ISFIFO(mode) else False
        if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
            return False
        return _posix_pipe_closed(fd)
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def _stdout_fd() -> int | None:
    try:
        fd = sys.stdout.fileno()
    except (OSError, ValueError, AttributeError):
        return None  # no stdout (pythonw), a closed one, or a stand-in
    return fd if isinstance(fd, int) else None


def reader_went_away(exc: OSError) -> bool:
    """True when *exc* is a pipe error (``BrokenPipeError``; on Windows also
    ``EINVAL`` with no file name) and stdout's own reader is gone. A pipe
    error while stdout is still read is some other pipe's, not ours. A probe
    that cannot tell counts as not gone (see the module docstring)."""
    if not _pipe_error(exc):
        return False
    fd = _stdout_fd()
    return fd is not None and _pipe_closed(fd) is True


@contextlib.contextmanager
def _argparse_reports_a_closed_stdout() -> Iterator[None]:
    """While the guarded call runs, argparse's ``--help`` / ``--version``
    writes report a closed stdout instead of swallowing it.

    ``ArgumentParser._print_message`` drops any ``OSError`` from its write,
    and the help is often longer than the buffer, so the closed reader
    shows at that write, never at the guard's final flush, and the command
    exited 0 (#29). Only a pipe error on ``sys.stdout`` itself changes:
    any other error is still dropped, as argparse does.
    """
    original = argparse.ArgumentParser._print_message

    def print_message(
        self: argparse.ArgumentParser, message: str, file: Any = None
    ) -> None:
        if not message:
            return
        file = file or sys.stderr
        try:
            file.write(message)
        except OSError as exc:
            if file is sys.stdout and _pipe_error(exc):
                raise _StdoutGone from exc
        except AttributeError:
            pass

    setattr(argparse.ArgumentParser, "_print_message", print_message)  # noqa: B010
    try:
        yield
    finally:
        setattr(argparse.ArgumentParser, "_print_message", original)  # noqa: B010


def _exit_quietly() -> NoReturn:
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):
        pass
    sys.exit(READER_GONE)


def _flush() -> None:
    flush = getattr(sys.stdout, "flush", None)
    if flush is None:
        return  # no stdout at all (pythonw, a service): nothing to guard
    try:
        flush()
    except ValueError:
        pass  # a command that closed or replaced stdout (the mcp server) owns it
    except OSError as exc:
        if not _pipe_error(exc):
            raise
        raise _StdoutGone from exc


def guard(call: Callable[[], _T]) -> _T:
    """Run *call*, flush stdout, and exit 141 quietly if the reader of stdout
    went away; any other error propagates. Output still buffered when *call*
    ends (or exits) is flushed here, inside the guard; a stdout the command
    itself closed, or a missing one, is left alone."""
    try:
        try:
            with _argparse_reports_a_closed_stdout():
                return call()
        finally:
            _flush()
    except _StdoutGone:
        _exit_quietly()
    except OSError as exc:
        if not reader_went_away(exc):
            raise
        _exit_quietly()
