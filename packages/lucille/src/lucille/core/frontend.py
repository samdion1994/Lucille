"""The language front-end contract every parser shares (#69).

Each language parses source into its own AST, but the containers around it
are the same, so they live here once and each language subclasses or
re-exports them:

* :class:`ParseResult` -- ``ast``, ``errors``, ``warnings``, ``statistics``
  and the computed ``success``; generic in the AST type
  (``lucille.cobol.ParseResult`` is ``ParseResult[CobolProgram]`` plus the
  copybook-expansion fields). :class:`ParseOutcome` is the protocol a
  cross-language reader types against; cobol, pl1 and asm all subclass
  :class:`ParseResult`, so their results satisfy it.
* :class:`BatchResult` -- one file of a batch run: its path, its result or
  why it has none.
* :class:`ParseStatistics` -- counts and timing of one parse.
* :class:`MemoryConfiguration` and :class:`SerializationConfig` -- parser
  options (the recorded-error cap; JSON output).

The error base is :class:`lucille.core.errors.ParseError`; ``errors`` holds
each language's subclass of it.
"""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Generic, Protocol, TypeVar, runtime_checkable

__all__ = [
    "BatchResult",
    "MemoryConfiguration",
    "ParseOutcome",
    "ParseResult",
    "ParseStatistics",
    "SerializationConfig",
]

AstT = TypeVar("AstT")
ResultT = TypeVar("ResultT")


@dataclass(kw_only=True)
class MemoryConfiguration:
    """Parser limits: the cap on how many errors one parse records.

    A parser stops recording errors once ``max_error_count`` is reached.
    There is no memory limit (the unenforced ``max_memory_mb``,
    ``enable_streaming`` and ``chunk_size_kb`` were removed in 2.0.0). To
    bound a parse, run it in :mod:`lucille.core.isolated` (a worker with a
    timeout); to measure memory, use ``lucille.cobol.profiling.ProfilerContext``.
    Keyword-only, so a positional call written for the old field order
    fails instead of setting the error cap.
    """

    DEFAULT_MAX_ERRORS: ClassVar[int] = 1000

    max_error_count: int = DEFAULT_MAX_ERRORS

    def __post_init__(self) -> None:
        """Validate the cap."""
        if self.max_error_count <= 0:
            raise ValueError(
                f"max_error_count must be positive, got {self.max_error_count}"
            )


@dataclass
class SerializationConfig:
    """Options for JSON serialization of an AST."""

    include_metadata: bool = True
    include_source_locations: bool = True
    compact_format: bool = False


@dataclass
class ParseStatistics:
    """Counts and timing of one parse.

    A language adds its own counters as dataclass fields of a subclass;
    :meth:`to_dict` and :meth:`reset` cover them. ``memory_peak_mb`` stays
    ``0.0`` (no parser measures memory).
    """

    lines_processed: int = 0
    lines_parsed: int = 0
    tokens_processed: int = 0
    memory_peak_mb: float = 0.0
    parse_time_seconds: float = 0.0
    total_time_ms: float = 0.0
    error_count: int = 0
    warning_count: int = 0
    _start_time: float | None = field(default=None, compare=False, repr=False)

    def reset(self) -> None:
        """Every field back to its default."""
        for f in dataclasses.fields(self):
            if f.default is not dataclasses.MISSING:
                setattr(self, f.name, f.default)
            elif f.default_factory is not dataclasses.MISSING:
                setattr(self, f.name, f.default_factory())

    def start_timing(self) -> None:
        """Start the clock (``perf_counter``: ``time()`` ticks every ~16 ms
        on Windows, so a fast parse measured 0.0 seconds)."""
        self._start_time = time.perf_counter()

    def end_timing(self) -> None:
        """Stop the clock and record the elapsed time."""
        if self._start_time is not None:
            self.parse_time_seconds = time.perf_counter() - self._start_time
            self.total_time_ms = self.parse_time_seconds * 1000.0

    def copy(self) -> ParseStatistics:
        """An independent, finished snapshot (no live start time).

        A parser hands each result a snapshot rather than its own live (and
        later ``reset()``) statistics, so reusing one parser cannot clobber
        an earlier result's statistics or time.
        """
        return dataclasses.replace(self, _start_time=None)

    def to_dict(self) -> dict[str, Any]:
        """The public fields, in declaration order."""
        return {
            f.name: getattr(self, f.name)
            for f in dataclasses.fields(self)
            if not f.name.startswith("_")
        }


@runtime_checkable
class ParseOutcome(Protocol):
    """What a cross-language reader may rely on in any parse result."""

    @property
    def ast(self) -> Any: ...

    @property
    def errors(self) -> list[Any]: ...

    @property
    def warnings(self) -> list[Any]: ...

    @property
    def success(self) -> bool: ...


@dataclass
class ParseResult(Generic[AstT]):
    """The result of one parse: the AST (``None`` when nothing usable was
    built), the errors and warnings, and the statistics."""

    ast: AstT | None
    errors: list[Any]
    warnings: list[str]
    statistics: ParseStatistics

    @property
    def success(self) -> bool:
        """An AST and no errors."""
        return self.ast is not None and not self.errors

    @property
    def has_warnings(self) -> bool:
        """Any warning at all."""
        return bool(self.warnings)


@dataclass
class BatchResult(Generic[ResultT]):
    """One file of a batch run: its result, or why it has none
    (``read_error`` is a string, which pickles on every platform)."""

    path: Path
    result: ResultT | None
    read_error: str | None
