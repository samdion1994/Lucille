"""
Codebase-wide unused code: copybooks nothing COPYs, programs nothing runs.

Per program, :class:`~.dead_code.DeadCodeAnalyzer` finds paragraphs no path
reaches. Across a codebase the questions are different, and reading the
source cannot answer them, because the answer is an absence over thousands
of files:

* **unused copybooks** -- a member in the copybook folders that no program
  COPYs (or ``EXEC SQL INCLUDE``\\ s), directly or through another copybook;
* **programs with no known caller** -- a program no other program CALLs,
  LINKs or XCTLs to (through its PROGRAM-ID or an ``ENTRY`` name) and no JCL
  step runs (``PGM=``, or the program an IKJEFT01 ``RUN PROGRAM`` or a
  DFSRRC00 ``PARM`` names).

Both are read off the :class:`~.codebase.CodebaseGraph` (which already holds
every COPY and CALL edge) and the JCL. "No known caller" is not "dead":
a CICS transaction, a scheduler, or a program in another language can start
a program these files never mention, so every answer carries the caveats
that could make it wrong -- a dynamic CALL whose targets are not all known,
programs that did not parse, no JCL given -- rather than reading as proof.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..jcl import JclParser
from .caveats import caveats_text
from .codebase import CodebaseGraph


@dataclass
class UnusedCodeReport:
    """What :class:`UnusedCodeAnalyzer` found."""

    #: ``{"member", "path"}`` per copybook file no program reaches.
    unused_copybooks: list[dict[str, str]] = field(default_factory=list)
    #: ``{"program_id", "path"}`` per program no program calls and no JCL runs.
    uncalled_programs: list[dict[str, str]] = field(default_factory=list)
    #: ``{"program_id", "path", "run_by"}`` per program a JCL step runs
    #: (``run_by``: ``"JCLFILE: JOB.STEP"`` entries).
    jcl_entry_points: list[dict[str, Any]] = field(default_factory=list)
    programs: int = 0
    copybooks: int = 0
    jcl_files: int = 0
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "unused_copybooks": list(self.unused_copybooks),
            "uncalled_programs": list(self.uncalled_programs),
            "jcl_entry_points": list(self.jcl_entry_points),
            "summary": {
                "programs": self.programs,
                "copybooks": self.copybooks,
                "jcl_files": self.jcl_files,
                "unused_copybooks": len(self.unused_copybooks),
                "uncalled_programs": len(self.uncalled_programs),
            },
            "caveats": list(self.caveats),
        }

    def to_text(self) -> str:
        lines = [
            f"{len(self.unused_copybooks)} of {self.copybooks} copybook(s) are "
            "COPYed by no program:"
        ]
        lines += [f"  {c['member']:<12} {c['path']}" for c in self.unused_copybooks]
        lines.append(
            f"{len(self.uncalled_programs)} of {self.programs} program(s) have no "
            "caller among these files"
            + (
                f" and no step in {self.jcl_files} JCL file(s) runs them"
                if self.jcl_files
                else ""
            )
            + ":"
        )
        lines += [
            f"  {p['program_id']:<12} {p['path']}" for p in self.uncalled_programs
        ]
        lines += caveats_text(self.caveats)
        return "\n".join(lines)


def _member(path: str) -> str:
    return Path(path).stem.upper()


class UnusedCodeAnalyzer:
    """Find unused copybooks and uncalled programs in *graph*.

    *copybook_dirs* are walked for every copybook file (any extension).
    *jcl_runs* maps a program name to the steps that run it
    (``"FILE: JOB.STEP"``), as :func:`jcl_runs_from_files` builds; None
    means no JCL was read, which the report says.
    """

    def __init__(
        self,
        graph: CodebaseGraph,
        copybook_dirs: Sequence[str] = (),
        jcl_runs: dict[str, list[str]] | None = None,
        jcl_files: int = 0,
    ) -> None:
        self.graph = graph
        self.copybook_dirs = list(copybook_dirs)
        self.jcl_runs = jcl_runs
        self.jcl_files = jcl_files

    def analyze(self) -> UnusedCodeReport:
        report = UnusedCodeReport(jcl_files=self.jcl_files)
        self._analyze_copybooks(report)
        has_parsed_programs = self._analyze_programs(report)
        self._append_caveats(report, has_parsed_programs)
        return report

    def _analyze_copybooks(self, report: UnusedCodeReport) -> None:
        graph = self.graph
        used_members = set(graph.members)
        used_paths = {
            os.path.abspath(e.path) for e in graph.copy_edges if e.path is not None
        }
        files: list[str] = []
        for directory in self.copybook_dirs:
            for dirpath, dirnames, filenames in os.walk(directory):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                files += [
                    os.path.join(dirpath, n)
                    for n in sorted(filenames)
                    if not n.startswith(".")
                ]
        report.copybooks = len(files)
        for path in files:
            if os.path.abspath(path) in used_paths or _member(path) in used_members:
                continue
            report.unused_copybooks.append({"member": _member(path), "path": path})
        if not self.copybook_dirs:
            report.caveats.append(
                "no copybook path given: unused copybooks were not looked for"
            )

    def _analyze_programs(self, report: UnusedCodeReport) -> bool:
        graph = self.graph
        # A program's call to itself -- directly, through one of its ENTRY
        # names (the edge's callee is still its PROGRAM-ID) or from one of
        # its contained programs (caller OUTER/INNER) -- is not a caller:
        # the report lists programs no *other* program CALLs (#951).
        called = {
            e.callee
            for e in graph.call_edges
            if e.caller != e.callee and not e.caller.startswith(e.callee + "/")
        }
        runs = self.jcl_runs or {}
        programs = [p for p in graph.programs if not p.parse_failed]
        report.programs = len(graph.programs)
        for node in sorted(graph.programs, key=lambda n: (n.program_id, n.path)):
            names = {node.program_id, *node.entries, _member(node.path)}
            run_by = sorted({step for name in names for step in runs.get(name, [])})
            if run_by:
                report.jcl_entry_points.append(
                    {"program_id": node.program_id, "path": node.path, "run_by": run_by}
                )
                continue
            if names & called or "/" in node.program_id:
                continue  # called, or a contained program (graph id OUTER/INNER)
            report.uncalled_programs.append(
                {"program_id": node.program_id, "path": node.path}
            )
        return bool(programs)

    def _append_caveats(
        self, report: UnusedCodeReport, has_parsed_programs: bool
    ) -> None:
        graph = self.graph
        failed = [p.path for p in graph.programs if p.parse_failed]
        if failed:
            report.caveats.append(
                f"{len(failed)} program(s) did not parse, so their CALLs are "
                "unknown: a program only they call reads as uncalled ("
                + ", ".join(failed[:5])
                + (", ..." if len(failed) > 5 else "")
                + ")"
            )
        dynamic = sorted({e.caller for e in graph.call_edges if not e.resolved})
        if dynamic:
            report.caveats.append(
                "a dynamic CALL whose targets are not all known is in "
                + ", ".join(dynamic[:5])
                + (", ..." if len(dynamic) > 5 else "")
                + "; a program only it reaches reads as uncalled"
            )
        if self.jcl_runs is None:
            report.caveats.append(
                "no JCL given (--jcl): every batch main program reads as "
                "uncalled; pass the job folder to tell them apart"
            )
        if has_parsed_programs:
            report.caveats.append(
                "a program started by a CICS transaction, a scheduler or code in "
                "another language has no caller in these files; check before "
                "deleting"
            )


def jcl_runs_from_files(
    paths: Iterable[str], proc_paths: Sequence[str] = ()
) -> tuple[dict[str, list[str]], int, list[str]]:
    """Program name -> ``"FILE: JOB.STEP"`` for every JCL step in *paths*
    (files, or folders walked for ``.jcl`` / ``.job`` / extensionless files);
    plus how many files were read and a problem message per file that could
    not be. Needs ``lucille.jcl``."""

    files: list[str] = []
    for raw in paths:
        if os.path.isdir(raw):
            for dirpath, dirnames, filenames in os.walk(raw):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                files += [
                    os.path.join(dirpath, n)
                    for n in sorted(filenames)
                    if Path(n).suffix.lower() in (".jcl", ".job", "")
                    and not n.startswith(".")
                ]
        else:
            files.append(raw)
    parser = JclParser(list(proc_paths))
    runs: dict[str, list[str]] = {}
    problems: list[str] = []
    for path in files:
        try:
            result = parser.parse_file(path)
        except (OSError, UnicodeDecodeError) as exc:
            problems.append(f"{path}: {exc}")
            continue
        for job in result.jobs:
            for step in job.steps:
                for program in step.effective_programs():
                    runs.setdefault(program.upper(), []).append(
                        f"{path}: {job.name}.{step.name}"
                    )
    return runs, len(files), problems
