"""What runs a COBOL program's suite for the features built on the engine.

A job step (`jobstream.runner`), `lu mock app` and `lu mock datasets`
scaffold a suite for a program and run it. They take a `SuiteEngine`
rather than calling `engine.generate_suite` / `engine.run_suite` by name,
so a caller (or a test) can hand them a stand-in, and `None` where they
accept it means "run no COBOL" (`lu mock app --no-mocks`). `ENGINE` is the
real one: both services, in process. Batch callers pass external DB2/IMS
brokers (`broker_handler` / `prepare_broker`) and `real_ims` on
`RunSuiteRequest`, keeping `SuiteEngine.run(request, out=None)` unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TextIO

from lucille.mock.engine.generate_suite import (
    GenerateSuiteRequest,
    GenerateSuiteResult,
    generate_suite,
)
from lucille.mock.engine.run_suite import RunSuiteRequest, RunSuiteResult, run_suite


class SuiteEngine(Protocol):
    """Scaffolds a suite and runs one."""

    def generate(
        self, request: GenerateSuiteRequest, out: TextIO | None = None
    ) -> GenerateSuiteResult: ...

    def run(
        self, request: RunSuiteRequest, out: TextIO | None = None
    ) -> RunSuiteResult: ...


@dataclass(frozen=True)
class InProcessEngine:
    """`engine.generate_suite` and `engine.run_suite`, called directly."""

    def generate(
        self, request: GenerateSuiteRequest, out: TextIO | None = None
    ) -> GenerateSuiteResult:
        return generate_suite(request, out)

    def run(
        self, request: RunSuiteRequest, out: TextIO | None = None
    ) -> RunSuiteResult:
        return run_suite(request, out)


ENGINE: SuiteEngine = InProcessEngine()
