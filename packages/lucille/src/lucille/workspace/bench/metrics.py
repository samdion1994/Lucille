"""Timing, file-measurement, and memory-footprint helpers for ``lucille bench``."""

from __future__ import annotations

import importlib
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.core.source_io import decode_source, detect_encoding, is_ebcdic_codec
from lucille.scan.api import ScannedFile
from lucille.workspace.bench.model import PhaseTimings

logger = logging.getLogger(__name__)

_PHASE_NAMES = ("discover", "read", "extract", "resolve", "write")


@dataclass
class FileStats:
    """Line counts, byte sizes, and encodings measured over scanned files."""

    lines: int = 0
    bytes: int = 0
    per_file: dict[str, tuple[int, int]] = field(default_factory=dict)
    extensionless_files: int = 0
    encodings: dict[str, int] = field(default_factory=dict)


class PhaseTimer:
    """Measure per-phase elapsed seconds from ``scan_repository`` progress events."""

    def __init__(
        self,
        inner: Callable[[str, int, int], None] | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._inner = inner
        self._clock = clock
        self._totals: dict[str, float] = dict.fromkeys(_PHASE_NAMES, 0.0)
        self._current: str | None = None
        self._started: float | None = None

    def _roll_over(self, next_phase: str | None, now: float) -> None:
        if self._current is not None and self._started is not None:
            elapsed = max(0.0, now - self._started)
            self._totals[self._current] = self._totals.get(self._current, 0.0) + elapsed
        self._current = next_phase
        self._started = now if next_phase is not None else None

    def __call__(self, phase: str, done: int, total: int) -> None:
        now = self._clock()
        if phase != self._current:
            self._roll_over(phase, now)
        if self._inner is not None:
            self._inner(phase, done, total)

    def finish(self) -> PhaseTimings:
        """Close out the active phase and return rounded per-phase seconds."""
        self._roll_over(None, self._clock())
        return PhaseTimings(
            discover=round(self._totals["discover"], 4),
            read=round(self._totals["read"], 4),
            extract=round(self._totals["extract"], 4),
            resolve=round(self._totals["resolve"], 4),
            write=round(self._totals["write"], 4),
        )


def _on_windows() -> bool:
    # A helper call prevents mypy from flagging cross-platform branches unreachable.
    return sys.platform == "win32"


def _on_macos() -> bool:
    return sys.platform == "darwin"


def _windows_peak_rss_mb() -> float | None:
    try:
        import ctypes

        windows_ctypes: Any = ctypes

        class _Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = windows_ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi = windows_ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
        )
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        handle = kernel32.GetCurrentProcess()
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return None
        return round(float(counters.PeakWorkingSetSize) / (1024.0 * 1024.0), 2)
    except (ImportError, OSError, AttributeError):
        logger.debug("could not query Windows peak RSS", exc_info=True)
        return None


def _posix_peak_rss_mb() -> float | None:
    try:
        resource_mod: Any = importlib.import_module("resource")
        self_rss = float(resource_mod.getrusage(resource_mod.RUSAGE_SELF).ru_maxrss)
        child_rss = float(
            resource_mod.getrusage(resource_mod.RUSAGE_CHILDREN).ru_maxrss
        )
    except (ImportError, OSError, AttributeError):
        logger.debug("could not query POSIX peak RSS", exc_info=True)
        return None
    divisor = 1024.0 * 1024.0 if _on_macos() else 1024.0
    return round((self_rss + child_rss) / divisor, 2)


def peak_rss_mb() -> tuple[float | None, str]:
    """Return ``(peak_rss_mb, scope_label)`` using Python stdlib only."""
    if _on_windows():
        value = _windows_peak_rss_mb()
        return value, ("process" if value is not None else "unavailable")
    value = _posix_peak_rss_mb()
    return value, ("process+children" if value is not None else "unavailable")


def _count_lines(data: bytes, encoding: str) -> int:
    if not data:
        return 0
    if encoding == "utf-16" or is_ebcdic_codec(encoding):
        return len(decode_source(data, encoding=encoding).splitlines())
    return len(data.splitlines())


def measure_files(repo: Path, files: Sequence[ScannedFile]) -> FileStats:
    """Measure line counts, byte sizes, and encodings once per scanned file."""
    stats = FileStats()
    enc_counts: Counter[str] = Counter()
    for record in files:
        target = repo / record.path
        if Path(record.path).suffix == "":
            stats.extensionless_files += 1
        try:
            data = target.read_bytes()
        except OSError:
            logger.debug(
                "could not read %s for line/encoding stats", target, exc_info=True
            )
            stats.per_file[record.path] = (0, 0)
            continue
        encoding = detect_encoding(data)
        enc_counts[encoding] += 1
        line_count = _count_lines(data, encoding)
        byte_count = len(data)
        stats.lines += line_count
        stats.bytes += byte_count
        stats.per_file[record.path] = (line_count, byte_count)
    stats.encodings = dict(sorted(enc_counts.items()))
    return stats
