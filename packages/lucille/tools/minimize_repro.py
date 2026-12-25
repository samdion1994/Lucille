#!/usr/bin/env python3
"""Delta-debugging (``ddmin``) minimal-reproducer isolation tool for Lucille.

Implements Andreas Zeller's ``ddmin`` algorithm to shrink a failing input file
(COBOL, JCL, PL/I, HLASM, definitions, or arbitrary text) down to a 1-minimal
reproducer that still triggers the target failure.

Python API::

    from minimize_repro import minimize_text

    result = minimize_text(source, predicate=lambda s: triggers_bug(s))
    print(result.format_stats())
    print(result.minimized_text)

CLI Usage::

    python tools/minimize_repro.py failing.cbl --cmd "lu cobol parse {file}" \\
        --stderr "RecursionError" -o minimal.cbl

    python tools/minimize_repro.py failing.jcl --timeout 5 -- \\
        python -c "import sys, lucille.jcl as j; j.parse_jcl(open(sys.argv[1]).read())"
"""

from __future__ import annotations

import argparse
import logging
import re
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

Granularity = Literal["lines", "chunks", "statements", "chars"]
GRANULARITIES: tuple[Granularity, ...] = ("lines", "chunks", "statements", "chars")

EXIT_OK = 0
EXIT_NOT_FAILING = 1
EXIT_ERROR = 2

_JCL_START_RE = re.compile(r"^//")
_JCL_CONTINUATION_RE = re.compile(r"^//\s+\S")


class OriginalDoesNotFailError(ValueError):
    """Raised when the initial input does not satisfy the failure predicate."""


class _BudgetExhausted(Exception):
    """Internal control-flow signal when ``max_probes`` is reached."""


@dataclass(frozen=True)
class MinimizeResult:
    """Result and statistics of a ``ddmin`` minimization run."""

    original_text: str
    minimized_text: str
    original_units: int
    minimized_units: int
    original_lines: int
    minimized_lines: int
    probes: int
    cache_hits: int
    granularity: Granularity
    exhausted_budget: bool = False

    def format_stats(self) -> str:
        """Return a concise human-readable reduction summary."""
        budget_note = " (probe budget reached)" if self.exhausted_budget else ""
        if self.granularity == "lines":
            return (
                f"{self.original_lines} lines -> {self.minimized_lines} lines "
                f"in {self.probes} probes{budget_note}"
            )
        return (
            f"{self.original_units} {self.granularity} -> "
            f"{self.minimized_units} {self.granularity} "
            f"({self.original_lines} lines -> {self.minimized_lines} lines) "
            f"in {self.probes} probes{budget_note}"
        )


def _count_lines(text: str) -> int:
    return len(text.splitlines())


def split_units(text: str, granularity: Granularity = "lines") -> list[str]:
    """Split *text* into atomic units whose concatenation equals *text*."""
    if not text:
        return []
    if granularity == "lines":
        return text.splitlines(keepends=True)
    if granularity == "chars":
        return list(text)
    if granularity == "chunks":
        return _split_chunks(text)
    if granularity == "statements":
        return _split_statements(text)
    raise ValueError(
        f"Unsupported granularity {granularity!r}; expected one of {GRANULARITIES}"
    )


def _split_chunks(text: str) -> list[str]:
    """Split text into blank-line-delimited blocks, preserving exact text."""
    lines = text.splitlines(keepends=True)
    chunks: list[str] = []
    current: list[str] = []
    in_blank_tail = False
    for line in lines:
        is_blank = not line.strip()
        if not is_blank and in_blank_tail:
            chunks.append("".join(current))
            current = [line]
            in_blank_tail = False
        else:
            current.append(line)
            if is_blank and current:
                in_blank_tail = True
    if current:
        chunks.append("".join(current))
    return chunks


def _looks_like_jcl(lines: Sequence[str]) -> bool:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return False
    jcl_lines = sum(1 for ln in non_empty[:20] if _JCL_START_RE.match(ln))
    return jcl_lines >= max(1, len(non_empty[:20]) // 2)


def _split_statements(text: str) -> list[str]:
    """Split text into statement-level units (JCL statements or delimited lines)."""
    lines = text.splitlines(keepends=True)
    if _looks_like_jcl(lines):
        return _split_jcl_statements(lines)
    return _split_delimited_statements(lines)


def _split_jcl_statements(lines: Sequence[str]) -> list[str]:
    units: list[str] = []
    current: list[str] = []
    for line in lines:
        starts_new = bool(_JCL_START_RE.match(line)) and not bool(
            _JCL_CONTINUATION_RE.match(line)
        )
        if starts_new and current:
            units.append("".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        units.append("".join(current))
    return units


def _split_delimited_statements(lines: Sequence[str]) -> list[str]:
    """Group lines until a line ends with ``.`` or ``;`` (COBOL / PL/I / SQL)."""
    units: list[str] = []
    current: list[str] = []
    for line in lines:
        current.append(line)
        stripped = line.rstrip()
        if stripped.endswith((".", ";")):
            units.append("".join(current))
            current = []
    if current:
        units.append("".join(current))
    return units


def _partition(length: int, n: int) -> list[tuple[int, int]]:
    """Partition ``range(length)`` into *n* balanced non-empty ``(start, end)`` slices."""
    count = min(max(n, 1), length)
    base, extra = divmod(length, count)
    slices: list[tuple[int, int]] = []
    start = 0
    for idx in range(count):
        size = base + (1 if idx < extra else 0)
        end = start + size
        slices.append((start, end))
        start = end
    return slices


class _ProbeRunner:
    """Memoizing predicate wrapper that tracks probe counts and probe budgets."""

    def __init__(
        self,
        predicate: Callable[[str], bool],
        *,
        max_probes: int | None = None,
    ) -> None:
        self._predicate = predicate
        self._max_probes = max_probes
        self._cache: dict[str, bool] = {}
        self.probes = 0
        self.cache_hits = 0
        self.exhausted_budget = False

    def test(self, candidate: str) -> bool:
        cached = self._cache.get(candidate)
        if cached is not None:
            self.cache_hits += 1
            return cached
        if self._max_probes is not None and self.probes >= self._max_probes:
            self.exhausted_budget = True
            raise _BudgetExhausted
        self.probes += 1
        outcome = bool(self._predicate(candidate))
        self._cache[candidate] = outcome
        return outcome


def _reduce_once(
    items: list[str], n: int, runner: _ProbeRunner
) -> tuple[list[str], int, bool]:
    """Attempt one ``ddmin`` reduction step (subsets first, then complements)."""
    slices = _partition(len(items), n)
    for start, end in slices:
        subset = items[start:end]
        if runner.test("".join(subset)):
            return subset, 2, True
    for start, end in slices:
        complement = items[:start] + items[end:]
        if complement and runner.test("".join(complement)):
            return complement, max(n - 1, 2), True
    return items, n, False


def minimize_text(
    text: str,
    predicate: Callable[[str], bool],
    *,
    granularity: Granularity = "lines",
    max_probes: int | None = None,
) -> MinimizeResult:
    """Shrink *text* using Zeller's ``ddmin`` algorithm until 1-minimal.

    Args:
        text: The failing input text to minimize.
        predicate: Callable returning ``True`` when the target failure reproduces.
        granularity: Splitting mode (``"lines"``, ``"chunks"``, ``"statements"``,
            or ``"chars"``).
        max_probes: Optional cap on predicate invocations. When hit, returns
            the smallest failing candidate found so far.

    Raises:
        OriginalDoesNotFailError: If ``predicate(text)`` returns ``False``.
        ValueError: If *granularity* is invalid or *max_probes* < 1.
    """
    if max_probes is not None and max_probes < 1:
        raise ValueError("max_probes must be >= 1")
    units = split_units(text, granularity)
    runner = _ProbeRunner(predicate, max_probes=max_probes)
    if not runner.test(text):
        raise OriginalDoesNotFailError(
            "Original input does not satisfy the failure predicate."
        )

    current = list(units)
    try:
        if current and runner.test(""):
            current = []
        else:
            n = 2
            while len(current) >= 2:
                current, n, reduced = _reduce_once(current, n, runner)
                if reduced:
                    continue
                if n < len(current):
                    n = min(len(current), 2 * n)
                else:
                    break
    except _BudgetExhausted:
        logger.debug("Probe budget (%s) exhausted during ddmin", max_probes)

    minimized = "".join(current)
    return MinimizeResult(
        original_text=text,
        minimized_text=minimized,
        original_units=len(units),
        minimized_units=len(current),
        original_lines=_count_lines(text),
        minimized_lines=_count_lines(minimized),
        probes=runner.probes,
        cache_hits=runner.cache_hits,
        granularity=granularity,
        exhausted_budget=runner.exhausted_budget,
    )


# ---------------------------------------------------------------------------
# Command-based predicate for CLI & integration use
# ---------------------------------------------------------------------------


def _substitute_command(
    command: Sequence[str] | str, candidate_path: Path, *, shell: bool
) -> list[str] | str:
    path_str = str(candidate_path)
    if shell:
        cmd_str = command if isinstance(command, str) else shlex.join(command)
        quoted = shlex.quote(path_str)
        if "{file}" in cmd_str:
            return cmd_str.replace("{file}", quoted)
        return f"{cmd_str} {quoted}"
    tokens = shlex.split(command) if isinstance(command, str) else list(command)
    if not tokens:
        raise ValueError("Command must not be empty")
    if any("{file}" in tok for tok in tokens):
        return [tok.replace("{file}", path_str) for tok in tokens]
    return [*tokens, path_str]


def make_command_predicate(
    command: Sequence[str] | str,
    *,
    expected_exit_code: int | None = None,
    stderr_pattern: str | None = None,
    stdout_pattern: str | None = None,
    output_pattern: str | None = None,
    timeout: float = 10.0,
    match_timeout: bool = False,
    suffix: str = ".txt",
    shell: bool = False,
    cwd: Path | None = None,
) -> Callable[[str], bool]:
    """Build a deterministic predicate that runs *command* on a temp file."""
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    stderr_re = re.compile(stderr_pattern) if stderr_pattern is not None else None
    stdout_re = re.compile(stdout_pattern) if stdout_pattern is not None else None
    output_re = re.compile(output_pattern) if output_pattern is not None else None
    has_criteria = any(
        x is not None for x in (expected_exit_code, stderr_re, stdout_re, output_re)
    )
    timeout_only = match_timeout and not has_criteria
    require_nonzero = not match_timeout and not has_criteria
    safe_suffix = suffix if not suffix or suffix.startswith(".") else f".{suffix}"

    def _matches(proc: subprocess.CompletedProcess[str]) -> bool:
        if timeout_only:
            return False
        if expected_exit_code is not None and proc.returncode != expected_exit_code:
            return False
        if require_nonzero and proc.returncode == 0:
            return False
        if stderr_re is not None and not stderr_re.search(proc.stderr):
            return False
        if stdout_re is not None and not stdout_re.search(proc.stdout):
            return False
        if output_re is not None and not output_re.search(proc.stdout + proc.stderr):
            return False
        return True

    def _predicate(candidate: str) -> bool:
        with tempfile.TemporaryDirectory(prefix="lucille-repro-") as tmpdir:
            candidate_path = Path(tmpdir) / f"candidate{safe_suffix}"
            candidate_path.write_text(candidate, encoding="utf-8")
            inv = _substitute_command(command, candidate_path, shell=shell)
            try:
                proc = subprocess.run(
                    inv,
                    shell=shell,
                    cwd=str(cwd) if cwd is not None else None,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return bool(match_timeout)
            return _matches(proc)

    return _predicate


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minimize_repro",
        description=(
            "Isolate a 1-minimal failing reproducer using Zeller's ddmin algorithm. "
            "Provide the test command via --cmd or after `--`."
        ),
    )
    parser.add_argument("input_file", type=Path, help="Path to the failing input file.")
    parser.add_argument(
        "--cmd",
        default=None,
        help=(
            "Command string to test each candidate. Use {file} where the temp file "
            "path should be substituted, or omit {file} to append it."
        ),
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Write minimized reproducer to this file (default: stdout).",
    )
    parser.add_argument(
        "--granularity",
        choices=GRANULARITIES,
        default="lines",
        help="Delta-debugging unit granularity (default: lines).",
    )
    parser.add_argument(
        "--exit-code",
        type=int,
        default=None,
        help="Expected exit code for reproduction (default: non-zero if no regex).",
    )
    parser.add_argument(
        "--stderr",
        default=None,
        help="Regex that must appear in stderr to count as reproducing.",
    )
    parser.add_argument(
        "--stdout",
        default=None,
        help="Regex that must appear in stdout to count as reproducing.",
    )
    parser.add_argument(
        "--match",
        default=None,
        help="Regex that must appear in stdout or stderr to count as reproducing.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Per-probe command timeout in seconds (default: 10.0).",
    )
    parser.add_argument(
        "--match-timeout",
        action="store_true",
        help="Treat command timeout as reproducing the failure (for hangs).",
    )
    parser.add_argument(
        "--max-probes",
        type=int,
        default=None,
        help="Optional cap on predicate invocations.",
    )
    parser.add_argument(
        "--suffix",
        default=None,
        help="Temp file suffix override (default: input file's suffix).",
    )
    parser.add_argument(
        "--shell",
        action="store_true",
        help="Execute --cmd via the system shell.",
    )
    return parser


def _split_argv(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    raw = list(argv)
    if "--" in raw:
        idx = raw.index("--")
        return raw[:idx], raw[idx + 1 :]
    return raw, []


def _resolve_cli_command(
    args: argparse.Namespace, trailing: Sequence[str]
) -> Sequence[str] | str:
    if args.cmd and trailing:
        raise ValueError(
            "Specify either --cmd or a trailing command after `--`, not both."
        )
    if args.cmd:
        return str(args.cmd)
    if trailing:
        return list(trailing)
    raise ValueError("A test command is required via --cmd or after `--`.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    flag_args, trailing = _split_argv(raw_argv)
    args = parser.parse_args(flag_args)
    try:
        if not args.input_file.is_file():
            raise FileNotFoundError(f"Input file not found: {args.input_file}")
        command = _resolve_cli_command(args, trailing)
        text = args.input_file.read_text(encoding="utf-8", errors="replace")
        suffix = args.suffix if args.suffix is not None else args.input_file.suffix
        predicate = make_command_predicate(
            command,
            expected_exit_code=args.exit_code,
            stderr_pattern=args.stderr,
            stdout_pattern=args.stdout,
            output_pattern=args.match,
            timeout=args.timeout,
            match_timeout=bool(args.match_timeout),
            suffix=suffix,
            shell=bool(args.shell),
        )
        result = minimize_text(
            text,
            predicate,
            granularity=args.granularity,
            max_probes=args.max_probes,
        )
    except OriginalDoesNotFailError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_NOT_FAILING
    except (FileNotFoundError, ValueError, re.error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(result.minimized_text, encoding="utf-8")
    else:
        sys.stdout.write(result.minimized_text)
    print(result.format_stats(), file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
