"""Relative GDG generations within one job, and their roll at its end.

z/OS fixes relative generation numbers when a job starts: `G(0)` is the
generation current then, `G(-1)` the one before it, and `G(+1)`, `G(+2)`
the generations this job creates, each a dataset of its own until the job
ends. Then the newest becomes `(0)` for the next job, and every other
generation moves down one per generation written.

`jobstream.runner.JobRun` keeps a GDG's newest generation under its base
name (what a reader naming the base alone reads, what the end-of-job
comparison checks). This module keeps the rest: the generations the data
folder gave as `BASE(0)`, `BASE(-1)`, ... files, and each `(+n)` the job
wrote, so a later step reading `(+1)` after `(+2)` was written still reads
`(+1)`. `carry_files` names what a carry folder holds after the job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

_GENERATION_RE = re.compile(r"^(?P<base>[^(]+)\((?P<generation>[+-]?\d+)\)$")

#: (newline-framed, LRECL) of a generation, each None when not known.
Layout = tuple[bool | None, int | None]


def split_generation(name: str) -> tuple[str, int] | None:
    """`("G.H", -1)` for `G.H(-1)` (any case), else None."""
    match = _GENERATION_RE.match(name.strip().upper())
    if match is None:
        return None
    return match.group("base"), int(match.group("generation"))


@dataclass
class Generation:
    """One generation's records (newlines off) and the layout they had."""

    records: list[bytes]
    layout: Layout = (None, None)
    #: The records could not be told apart (no record length fits): one
    #: entry holding the generation's bytes, handed over as they are.
    raw: bool = False

    @classmethod
    def unsplit(cls, data: bytes) -> Generation:
        return cls([data], (False, None), raw=True)

    def framed(self, line_sequential: bool, record_length: int | None) -> bytes:
        """The records as a reader with this framing reads them; a reader
        that says nothing (a utility) gets the generation's own layout,
        newline framing when that is unknown too."""
        if self.raw:
            return b"".join(self.records)
        if not line_sequential and not record_length:
            kept_lines, kept_lrecl = self.layout
            line_sequential, record_length = bool(kept_lines), kept_lrecl
            if kept_lines is None and kept_lrecl is None:
                line_sequential = True
        if line_sequential:
            return b"".join(r + b"\n" for r in self.records)
        if record_length:
            return b"".join(
                r[:record_length].ljust(record_length) for r in self.records
            )
        return b"".join(self.records)


@dataclass
class GdgGenerations:
    """The generations of every GDG one job touches, other than the newest
    (which `JobRun` keeps under the base name)."""

    #: Base -> {generation <= 0: the file the data folder gave as BASE(g)}.
    given: dict[str, dict[int, Path]] = field(default_factory=dict)
    #: Base -> {n > 0: generation (+n) as this job wrote it}.
    written: dict[str, dict[int, Generation]] = field(default_factory=dict)

    def note_given(self, name: str, path: Path) -> tuple[str, int] | None:
        """Register a data-folder file named `BASE(g)`, g <= 0; returns
        (base, g) for one, None for any other name."""
        parsed = split_generation(name)
        if parsed is None or parsed[1] > 0:
            return None
        base, generation = parsed
        self.given.setdefault(base, {})[generation] = path
        return parsed

    def note_written(self, base: str, generation: int, kept: Generation) -> None:
        self.written.setdefault(base, {})[generation] = kept

    def written_generation(self, base: str, generation: int) -> Generation | None:
        return self.written.get(base, {}).get(generation)

    def given_file(self, base: str, generation: int) -> Path | None:
        path = self.given.get(base, {}).get(generation)
        return path if path is not None and path.is_file() else None

    def rolled(self, base: str, job_start: bytes | None) -> list[bytes]:
        """The generations of `base` newest first once the job ends: those
        it wrote, then the one current when it started (`job_start`), then
        the older ones the data folder gave. Index 0 is the next job's
        `(0)`, index 1 its `(-1)`, and so on."""
        out = [
            self.written[base][n].framed(False, None)
            for n in sorted(self.written.get(base, {}), reverse=True)
        ]
        if job_start is not None:
            out.append(job_start)
        older = self.given.get(base, {})
        for generation in sorted((g for g in older if g < 0), reverse=True):
            if older[generation].is_file():
                out.append(older[generation].read_bytes())
        return out

    def carry_files(self, base: str, job_start: bytes | None) -> dict[str, bytes]:
        """File name -> content of every `BASE(g)` a carry folder holds
        after the job, for a GDG it wrote a generation of."""
        return {
            f"{base}({-index if index else 0})": data
            for index, data in enumerate(self.rolled(base, job_start))
        }
