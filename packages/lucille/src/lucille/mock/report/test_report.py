"""`lu mock report`: one document saying what a test suite proves.

Every other subcommand answers one question (does it lint, does it pass,
which mutants survive). This one runs or reads all of them for one
program/`.cut` pair and joins the answers into a single report, step by
step, ending in a verdict per test case:

1. environment   -- toolchain, versions, AI assistant mode
2. understand    -- paragraphs, entry points, dead code, complexity
3. rules         -- business rules (lucille cobol's BusinessRuleExtractor)
3b. analysis     -- every other lu cobol analyzer: health, complexity,
                    call graph, lint, duplicates, interface, data xref
                    (report/program_analysis.py)
4. inventory     -- test cases, their PERFORM targets, assertion labels
5. lint          -- the static refusal gate (`lu mock lint`)
6. scenarios     -- branch-arm coverage the fixture generator can reach
7. run           -- pass/fail per case (`run --json-report`)
8. coverage      -- executed lines of the original .cbl
9. mutation      -- which changes the suite would catch (`mutate`)
10. dialect      -- GnuCOBOL vs IBM Enterprise COBOL risks per case
11. verdict      -- verification level per case + findings

Steps 7-9 are read from JSON a previous run wrote (`--run-json`,
`--coverage-json`, `--mutation-json`) or produced on the spot
(`--execute`, `--mutate`), so an assistant that already ran the suite does
not pay for it twice. A step that could not run says so and why; it is
never silently left out, and nothing downstream claims more than the steps
that actually ran support.

Verification levels (per test case, the highest one reached in order):

* L0 static   -- the suite passes the refusal gate: nothing escapes
* L1 executed -- the case passed in a real GnuCOBOL run
* L2 strong   -- it asserts something, and the suite's mutation score is
                 at or above the threshold
* L3 dialect-checked -- no high/medium dialect risk is reachable from its
                 PERFORM target
* L4 mainframe-confirmed -- never computed here: it needs the same test
                 run on z/OS (`lu mock export`), which is outside what
                 this machine can observe
"""

from __future__ import annotations

import json
import logging
import math
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from lucille import __version__
from lucille.mock.debugging_lines import activate_debugging_lines
from lucille.mock.report.artifacts import fresh_result

logger = logging.getLogger(__name__)

REPORT_VERSION = 1
LEVELS = ("L0", "L1", "L2", "L3")
LEVEL_TITLES = {
    "L0": "Static",
    "L1": "Executed",
    "L2": "Strong",
    "L3": "Dialect-checked",
    "L4": "Mainframe-confirmed",
}
DEFAULT_MUTATION_THRESHOLD = 80.0
_NON_FLOW_EDGES = frozenset(
    {"FALL_THROUGH", "CALL", "CALL_DYNAMIC", "DYNAMIC_CALL", "CANCEL"}
)
_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "info": 3}


@dataclass
class ReportOptions:
    program: Path
    cut: Path
    copybook_paths: list[str] = field(default_factory=list)
    run_json: Path | None = None
    coverage_json: Path | None = None
    mutation_json: Path | None = None
    journal: Path | None = None
    execute: bool = False
    mutate: bool = False
    scenarios: str = "branches"  # happy | branches | all | none
    seed: int | None = None
    timeout: int | None = None
    mutation_threshold: float = DEFAULT_MUTATION_THRESHOLD
    probe_toolchain: bool = True
    #: With --execute/--mutate, reuse the results `run`/`mutate` saved in
    #: `.lucille/` when they were computed from exactly this program,
    #: suite and copybooks (issue #352); False re-runs them (`--rerun`).
    reuse: bool = True
    #: `--mainframe-output DIR`: offline z/OS JES spool / dataset artifacts
    #: compared against the local run to promote matching cases to L4.
    mainframe_output: Path | None = None
    #: Optional `[mock.dialect]` compiler config (loaded from lucille.toml
    #: when None) used to filter neutralized dialect risks.
    dialect: Any | None = None


@dataclass
class Step:
    id: str
    title: str
    status: str = "ok"  # ok | warn | fail | skipped
    summary: str = ""
    command: str | None = None
    duration_ms: int = 0
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "command": self.command,
            "durationMs": self.duration_ms,
            "details": self.details,
        }


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _copybook_flags(paths: list[str]) -> str:
    return "".join(f" --copybook-path {p}" for p in paths)


def _load_json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, f"{path} does not exist"
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"{path} could not be read as JSON ({exc})"
    if not isinstance(value, dict):
        return None, f"{path} is not a JSON object"
    return value, None


class _Timer:
    def __init__(self, step: Step) -> None:
        self.step = step

    def __enter__(self) -> Step:
        self.start = time.perf_counter()
        return self.step

    def __exit__(self, *exc: object) -> None:
        self.step.duration_ms = int((time.perf_counter() - self.start) * 1000)


@dataclass
class _Program:
    """The parsed program plus the line map back to the original .cbl."""

    ast: Any
    original_lines: list[str]
    line_map: dict[int, int] | None  # parsed line -> original line (1-based)
    expanded: bool


def _parse_program(options: ReportOptions) -> tuple[_Program | None, str | None]:
    from lucille.cobol import parse_cobol
    from lucille.core.lines import split_source_lines
    from lucille.mock._lines import read_utf8_source
    from lucille.mock.analysis.flow_targets import normalize_flow_targets
    from lucille.mock.report.coverage import _matching_index_map

    raw = read_utf8_source(options.program)
    original_lines = split_source_lines(raw)
    source = raw
    expanded = False
    if options.copybook_paths and re.search(r"\bCOPY\b", raw, re.IGNORECASE):
        try:
            from lucille.cobol.api import expand_copybooks

            source = expand_copybooks(
                raw, copybook_paths=options.copybook_paths
            ).expanded_source
            expanded = True
        except Exception as exc:  # noqa: BLE001 -- reported as the step's reason
            return None, f"copybook expansion failed: {exc}"
    result = parse_cobol(
        activate_debugging_lines(source), filename=options.program.name
    )
    normalize_flow_targets(result.ast)
    if result.ast is None or not result.success:
        errors = "; ".join(str(e) for e in result.errors[:3])
        return None, f"parse failed: {errors or 'no AST'}"
    line_map: dict[int, int] | None = None
    if expanded:
        index = _matching_index_map(original_lines, split_source_lines(source))
        line_map = {b + 1: a + 1 for b, a in index.items()}
    return _Program(result.ast, original_lines, line_map, expanded), None


def _orig(program: _Program, line: int | None) -> int | None:
    if line is None or line <= 0:
        return None
    if program.line_map is None:
        return line
    return program.line_map.get(line)


#: lu cobol rejoins EXEC tokens with spaces the source never had:
#: `SEGMENT ( CLAIM-SEG )` reads back as `SEGMENT (CLAIM-SEG)`.
_EXEC_PAREN_SPACING_RE = re.compile(r"(?<=\()\s+|\s+(?=\))")


def _boundaries(
    program: _Program, test_cases: list[Any], cases: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Every boundary statement lucille mock's splicer knows (one row per
    statement, in source order), with the cases whose MOCKs match it and
    the cases whose PERFORM reaches its paragraph without mocking it.
    Matching is `directive_matches_site`, the rule `run` itself uses, so a
    row's "mocked by" is exactly what a run would splice."""
    from lucille.mock.analysis.mock_surface import _TERMINATOR_LABELS, analyze
    from lucille.mock.analysis.refusal._gates import directive_matches_site

    surface = analyze(program.ast)
    # Keyed by .cut line: TESTCASE names may repeat (issue #304).
    mocks = {tc.line or None: tc.mocks for tc in test_cases}
    rows = []
    for site in sorted(surface.boundary_sites, key=lambda s: s.line):
        if site.category is None and site.label in _TERMINATOR_LABELS:
            continue
        mocked_by = [
            c["name"]
            for c in cases
            if any(directive_matches_site(m, site) for m in mocks.get(c["line"], []))
        ]
        reached_by = [
            c["name"]
            for c in cases
            if site.paragraph_name in c["reach"] and c["name"] not in mocked_by
        ]
        rows.append(
            {
                "kind": site.label,
                "category": site.category.keyword if site.category else None,
                "target": _EXEC_PAREN_SPACING_RE.sub(
                    "", (site.match_text or ", ".join(site.keys)).strip()
                ),
                "paragraph": site.paragraph_name,
                "line": _orig(program, site.line),
                "mockable": site.category is not None,
                "mq": site.is_mq,
                "mockedBy": mocked_by,
                "reachedUnmockedBy": reached_by,
            }
        )
    return rows


def _paragraph_of(node: str) -> str:
    """Program-flow synthesizes branch nodes like `1000-X__IF_1`; they belong
    to the paragraph they sit in."""
    return node.split("__", 1)[0]


def _section_members(ast: Any) -> dict[str, list[str]]:
    """SECTION name -> its named paragraphs, from the AST."""
    procedure = ast.get_division("PROCEDURE") if ast is not None else None
    if procedure is None:
        return {}
    return {
        name: [p.paragraph_name for p in section.paragraphs if p.paragraph_name]
        for name, section in getattr(procedure, "_sections", {}).items()
    }


def _reach(
    start: str,
    thru: str | None,
    order: list[str],
    edges: dict[str, set[str]],
    sections: dict[str, list[str]] | None = None,
) -> set[str]:
    """Paragraphs a `PERFORM start [THRU thru]` can execute: the range
    itself plus everything reachable from it over PERFORM/GO TO/branch
    edges (fall-through is excluded -- a PERFORMed paragraph returns at its
    end instead of falling into the next one). A reached SECTION also
    reaches every paragraph in it (`sections`, name -> member paragraphs):
    the flow graph links those only by FALL_THROUGH edges, so `PERFORM S2`
    reached `S2` alone (issue #292)."""
    seeds = [start]
    if thru and start in order and thru in order:
        i, j = order.index(start), order.index(thru)
        if i <= j:
            seeds = order[i : j + 1]
    seen: set[str] = set()
    stack = list(seeds)
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(edges.get(node, ()))
        stack.extend((sections or {}).get(node, ()))
    return seen


def _project_config() -> Any:
    """The project config `lu mock report` itself runs under (the
    `--config`/`--no-config` choice travels in a context variable), or
    None when it cannot be read: the report command already refused a
    malformed one before getting here."""
    from lucille.mock.project.config import ConfigError, load_config

    try:
        return load_config()
    except ConfigError:
        logger.debug("no project config for the report's run", exc_info=True)
        return None


def _run_step(
    options: ReportOptions, run_json: Path, coverage_json: Path
) -> tuple[int, str]:
    """Run the suite in this process (the engine's `run_suite`), writing
    its JSON report and coverage to the given paths; returns the exit code
    and everything the run printed."""
    import io

    from lucille.mock.engine.run_suite import RunSuiteRequest, run_suite

    request = RunSuiteRequest(
        program=str(options.program),
        cut=str(options.cut),
        json_report=str(run_json),
        coverage_json=str(coverage_json),
        copybook_path=list(options.copybook_paths),
        _config=_project_config(),
    )
    if options.timeout:
        request.timeout = options.timeout
    out = io.StringIO()
    try:
        code = run_suite(request, out=out).exit_code
    except Exception as exc:  # a crash is this step's failure, not the report's
        logger.debug("the report's run crashed", exc_info=True)
        return 1, f"{out.getvalue()}{type(exc).__name__}: {exc}"
    return code, out.getvalue()


def _mutate_step(options: ReportOptions, mutation_json: Path) -> tuple[int, str]:
    """Mutation-test the suite in this process and write its JSON report
    (and the saved result `--mutate` reuses later), as `lu mock mutate
    --json-report` would; returns an exit code and the notes it made."""
    from types import SimpleNamespace

    from lucille.core.output import render
    from lucille.mock.engine.common import _apply_config_to_args, _save_result
    from lucille.mock.mutation.report import format_console, to_json_dict
    from lucille.mock.mutation.runner import run_mutation
    from lucille.mock.report.artifacts import fingerprint

    args = SimpleNamespace(
        copybook_path=list(options.copybook_paths), _config=_project_config()
    )
    _apply_config_to_args(args, options.program)
    inputs = fingerprint(options.program, options.cut, args.copybook_path)
    try:
        problems, outcome, notes = run_mutation(
            options.program, options.cut, args.copybook_path
        )
    except Exception as exc:  # a crash is this step's failure, not the report's
        logger.debug("the report's mutation run crashed", exc_info=True)
        return 1, f"{type(exc).__name__}: {exc}"
    lines = [f"lu mock mutate: {note}" for note in notes]
    if problems or outcome is None:
        lines += [f"lu mock mutate: {problem}" for problem in problems]
        return 1, "\n".join(lines)
    text = render(to_json_dict(outcome))
    if outcome.complete:
        _save_result(
            "mutate", options.cut, options.program, "mutation", text, args, inputs
        )
    mutation_json.write_text(text, encoding="utf-8")
    lines.append(format_console(outcome))
    return (0 if outcome.complete else 1), "\n".join(lines)


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.rstrip().splitlines()[-lines:])


def _failure_messages(entry: dict[str, Any]) -> list[str]:
    return [
        str(f.get("message"))
        for f in entry.get("failures") or []
        if isinstance(f, dict) and f.get("message")
    ]


def _first_line(text: str) -> str:
    """The first line that names an error, else the first non-blank one:
    cobc puts an "in paragraph 'X':" context line ahead of the error."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if "error" in line.lower():
            return line
    return lines[0] if lines else text


def _exact_mutation_percent(totals: dict[str, Any], raw_score: Any) -> Fraction | None:
    """The mutation score as an exact percentage: from the killed /
    timeout / survived counts when the report carries them (what
    `MutationOutcome.score_below` compares), else from the 0..1 `score`
    read as its decimal text. None when there is no score at all."""
    counts = [totals.get(k) for k in ("killed", "timeouts", "survived")]
    if all(type(c) is int for c in counts):
        killed, timeouts, survived = (int(str(c)) for c in counts)
        scored = killed + timeouts + survived
        if scored > 0:
            return Fraction(100 * (killed + timeouts), scored)
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
        return Fraction(str(raw_score)) * 100
    return None


def _probe_toolchain() -> dict[str, Any]:
    try:
        from lucille.mock.runtime.status import probe

        return probe().to_dict()
    except Exception as exc:  # noqa: BLE001 -- reported, not fatal
        return {"ready": False, "error": str(exc), "checks": []}


def _ai_mode() -> dict[str, Any]:
    try:
        from lucille.mock.project.ai_mode import resolve_mode
        from lucille.mock.project.config import load_config

        return resolve_mode(load_config()).to_dict()
    except Exception as exc:  # noqa: BLE001 -- a malformed config is reported
        return {"error": str(exc)}


def _summarize_toolchain(env: Step, toolchain: dict[str, Any] | None) -> None:
    if toolchain is None:
        env.summary = "Toolchain probe skipped."
    elif toolchain.get("ready"):
        env.summary = (
            f"GnuCOBOL toolchain ready ({toolchain.get('cobc_version')}); "
            f"lucille {__version__}."
        )
    else:
        env.status = "warn"
        env.summary = (
            "GnuCOBOL toolchain not ready: only static steps can run "
            "here. `lu mock setup --check` says what is missing."
        )


def _complexity_by_procedure(program: _Program) -> dict[str, dict[str, Any]]:
    complexity: dict[str, dict[str, Any]] = {}
    try:
        from lucille.cobol.api import ComplexityAnalyzer

        for proc in ComplexityAnalyzer().analyze(program.ast).to_dict()["procedures"]:
            complexity[proc["name"]] = proc
    except Exception:  # noqa: BLE001 -- older lu cobol: no complexity
        logger.debug("complexity analysis failed", exc_info=True)
        complexity = {}
    return complexity


def _paragraph_entry(
    node: dict[str, Any],
    program: _Program,
    complexity: dict[str, dict[str, Any]],
    unreachable: set[str],
    leading_sentences_node: str,
) -> dict[str, Any]:
    name = node["name"]
    c = complexity.get(name, {})
    return {
        "name": name,
        "type": node.get("type"),
        "line": _orig(program, (node.get("location") or {}).get("line")),
        "statements": node.get("statement_count"),
        "entry": bool(node.get("is_entry_point")),
        # The holder for any sentences written before the PROCEDURE
        # DIVISION's first paragraph name (an ENTRY statement, typically) --
        # not a real paragraph, so no TESTCASE can ever PERFORM it. Flagging
        # it "untested" would be a permanent false positive for every
        # program shaped this way.
        "isLeadingSentences": name == leading_sentences_node,
        "unreachable": name in unreachable,
        "complexity": c.get("cyclomatic_complexity"),
        "rating": c.get("rating"),
        "testedBy": [],
        "reachedBy": [],
        "risks": 0,
    }


def _flow_edges(flow: dict[str, Any]) -> dict[str, set[str]]:
    """Paragraph -> the paragraphs it reaches over flow edges (not fall-through)."""
    edges: dict[str, set[str]] = {}
    for edge in flow.get("edges") or []:
        if edge.get("type") in _NON_FLOW_EDGES:
            continue
        source = _paragraph_of(str(edge.get("source", "")))
        target = _paragraph_of(str(edge.get("target", "")))
        if source and target and source != target:
            edges.setdefault(source, set()).add(target)
    return edges


def _rule_entry(rule: dict[str, Any], program: _Program) -> dict[str, Any]:
    branches = rule.get("branches") or []
    return {
        "id": rule.get("rule_id"),
        "kind": rule.get("kind"),
        "procedure": rule.get("procedure"),
        "line": _orig(program, (rule.get("location") or {}).get("line")),
        "statement": rule.get("statement"),
        "condition": rule.get("formula") or rule.get("condition"),
        "branches": [
            {"label": b.get("label"), "condition": b.get("condition")} for b in branches
        ],
        "outputs": rule.get("outputs") or [],
        "citedBy": [],
    }


def _case_entry(test_case: Any, own: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "name": test_case.name,
        "line": test_case.line or None,
        "tags": list(test_case.tags),
        "perform": test_case.perform_target,
        "performThru": test_case.perform_thru,
        "mocks": len(test_case.mocks),
        "assertions": {
            "total": len(own),
            "intent": sum(1 for a in own if a["label"] == "intent"),
            "characterization": sum(1 for a in own if a["label"] == "characterization"),
            "unlabelled": sum(1 for a in own if a["label"] is None),
        },
        "status": "not_run",
        "failures": [],
        "reach": [],
        "risks": [],
        "level": None,
        "levelReason": "",
    }


def _mutation_notes(step: Step, totals: dict[str, Any], report: dict[str, Any]) -> None:
    """Append the equivalent-mutant and excluded-case notes to the summary."""
    equivalent = totals.get("equivalent")
    if type(equivalent) is int and equivalent > 0:
        step.summary += (
            f" {equivalent} equivalent mutant(s), which no test can "
            "kill, are left out of the score."
        )
    excluded = report.get("excludedCases") or []
    if excluded:
        step.summary += (
            f" Scored without {len(excluded)} case(s) that fail on the "
            "unmutated program ("
            + ", ".join(str(name) for name in excluded)
            + "): only the passing cases could kill a mutant."
        )
        step.details["excludedCases"] = list(excluded)


def _case_level(case: dict[str, Any], mutation_ok: bool, parsed: bool) -> None:
    """Set one case's proof level (L0..L3) and the reason for it."""
    case["level"] = "L0"
    case["levelReason"] = "Passes the static gate; not proven by a run."
    if case["status"] != "passed":
        if case["status"] in ("failed", "crashed"):
            case["levelReason"] = "Failed in the GnuCOBOL run."
        return
    case["level"] = "L1"
    case["levelReason"] = "Passed under GnuCOBOL."
    if case["assertions"]["total"] == 0:
        case["levelReason"] += (
            " It asserts nothing, so it only proves the paragraph runs."
        )
        return
    if not mutation_ok:
        case["levelReason"] += " Mutation score below threshold or not measured."
        return
    case["level"] = "L2"
    case["levelReason"] = "Passed and the suite kills mutants."
    blocking = [r for r in case["risks"] if r["severity"] in ("high", "medium")]
    if blocking:
        case["levelReason"] += (
            f" Reaches {len(blocking)} dialect risk(s), so it is "
            f"proven on GnuCOBOL only."
        )
        return
    if not parsed:
        return
    case["level"] = "L3"
    case["levelReason"] = (
        "Passed, suite kills mutants, and no dialect risk is reachable. "
        "L4 needs the same test on z/OS."
    )


@dataclass
class _ReportBuild:
    """The state `build_report` threads through its steps: each method runs
    one step of the report (appending its `Step`) and records what later
    steps and the final document read."""

    options: ReportOptions
    steps: list[Step] = field(default_factory=list)
    program: _Program | None = None
    flow: dict[str, Any] = field(default_factory=dict)
    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    edges: dict[str, set[str]] = field(default_factory=dict)
    rules: list[dict[str, Any]] = field(default_factory=list)
    rules_available: bool = False
    analysis: dict[str, Any] = field(default_factory=dict)
    suite: Any = None
    cases: list[dict[str, Any]] = field(default_factory=list)
    assertions: list[dict[str, Any]] = field(default_factory=list)
    # PROVIDER template name -> the expanded rows' names (#328).
    expanded_names: dict[str, list[str]] = field(default_factory=dict)
    boundaries: list[dict[str, Any]] = field(default_factory=list)
    lint_problems: list[str] = field(default_factory=list)
    scenario_coverage: dict[str, Any] | None = None
    workdir: Path | None = None
    run_json: Path | None = None
    coverage_json: Path | None = None
    reused_note: str = ""
    run_errors: list[str] = field(default_factory=list)
    run_report: dict[str, Any] | None = None
    coverage_report: dict[str, Any] | None = None
    coverage_step: Step | None = None
    mutation_json: Path | None = None
    mutation_reused: str = ""
    mutation_report: dict[str, Any] | None = None
    mutation_passes: bool = False
    mutation_step: Step | None = None
    risks: list[dict[str, Any]] = field(default_factory=list)
    verdict_step: Step | None = None

    def _work_dir(self) -> Path:
        """The scratch directory `--execute`/`--mutate` write their JSON to,
        made only when one of them actually runs; `build_report` removes it
        once the document holds what was read from it."""
        if self.workdir is None:
            self.workdir = Path(tempfile.mkdtemp(prefix="lucille-mock-report-"))
        return self.workdir

    @property
    def program_rel(self) -> str:
        return self.options.program.name

    @property
    def cut_rel(self) -> str:
        return self.options.cut.name

    @property
    def cb(self) -> str:
        return _copybook_flags(self.options.copybook_paths)

    # 1. Environment ------------------------------------------------------

    def check_environment(self) -> None:
        env = Step("environment", "Check the environment")
        with _Timer(env):
            details: dict[str, Any] = {
                "lucille": __version__,
                "python": sys.version.split()[0],
            }
            toolchain = None
            if self.options.probe_toolchain:
                toolchain = _probe_toolchain()
                details["toolchain"] = toolchain
            details["aiMode"] = _ai_mode()
            env.details = details
            _summarize_toolchain(env, toolchain)
            env.command = "lu mock setup --check"
        self.steps.append(env)

    # 2. Understand -------------------------------------------------------

    def understand_program(self) -> None:
        understand = Step(
            "understand",
            "Understand the program",
            command=f"lu cobol analyze program-flow {self.program_rel}",
        )
        with _Timer(understand):
            program, reason = _parse_program(self.options)
            self.program = program
            if program is None:
                understand.status = "fail"
                understand.summary = f"Could not parse {self.program_rel}: {reason}"
            else:
                self._map_flow(understand, program)
        self.steps.append(understand)

    def _map_flow(self, understand: Step, program: _Program) -> None:
        from lucille.cobol.api import LEADING_SENTENCES_NODE, ProgramFlowAnalyzer

        flow = ProgramFlowAnalyzer().analyze(program.ast).to_dict()
        self.flow = flow
        complexity = _complexity_by_procedure(program)
        unreachable = set(flow.get("unreachable_nodes") or [])
        for node in flow.get("nodes") or []:
            self.order.append(node["name"])
            self.paragraphs.append(
                _paragraph_entry(
                    node, program, complexity, unreachable, LEADING_SENTENCES_NODE
                )
            )
        self.edges = _flow_edges(flow)
        understand.details = {
            "programName": flow.get("program_name"),
            "entryPoints": flow.get("entry_points") or [],
            "unreachable": sorted(unreachable),
            "copybooksExpanded": program.expanded,
            "complexityAvailable": bool(complexity),
        }
        understand.summary = (
            f"{len(self.paragraphs)} paragraph(s), entry point "
            f"{', '.join(flow.get('entry_points') or ['(none)'])}, "
            f"{len(unreachable)} unreachable."
        )
        if unreachable:
            understand.status = "warn"

    # 3. Business rules ---------------------------------------------------

    def extract_rules(self) -> None:
        rules_step = Step(
            "rules",
            "Extract business rules",
            command=f"lu cobol analyze business-rules {self.program_rel}",
        )
        with _Timer(rules_step):
            if self.program is None:
                rules_step.status = "skipped"
                rules_step.summary = "Skipped: the program did not parse."
            else:
                self._collect_rules(rules_step, self.program)
        self.steps.append(rules_step)

    def _collect_rules(self, rules_step: Step, program: _Program) -> None:
        from lucille.cobol.api import BusinessRuleExtractor

        self.rules_available = True
        extracted = BusinessRuleExtractor().analyze(program.ast).to_dict()
        for rule in extracted.get("rules") or []:
            if rule.get("technical") or rule.get("in_dead_code"):
                continue
            self.rules.append(_rule_entry(rule, program))
        rules_step.summary = f"{len(self.rules)} business rule(s) found."
        rules_step.details = {
            "technicalExcluded": (extracted.get("summary") or {}).get(
                "technical_rules_excluded"
            )
        }

    # 3b. Program analysis ------------------------------------------------

    def analyze_program(self) -> None:
        analysis_step = Step(
            "analysis",
            "Analyze the program",
            command=(
                f"lu cobol analyze {self.program_rel}; lu cobol lint {self.program_rel}"
            ),
        )
        with _Timer(analysis_step):
            from lucille.mock.report import program_analysis

            if self.program is None:
                analysis = program_analysis.unavailable("the program did not parse.")
                analysis_step.status = "skipped"
            else:
                parsed = self.program
                analysis = program_analysis.analyze_program(
                    parsed.ast, self.flow, lambda line: _orig(parsed, line)
                )
                if analysis["failed"]:
                    analysis_step.status = "warn"
                analysis_step.details = {
                    "ran": list(analysis["ran"]),
                    "failed": list(analysis["failed"]),
                }
            analysis_step.summary = program_analysis.summarize(analysis)
            self.analysis = analysis
        self.steps.append(analysis_step)

    # 4. Inventory --------------------------------------------------------

    def inventory_suite(self) -> None:
        inventory = Step("inventory", "Inventory the test suite")
        with _Timer(inventory):
            from lucille.mock.analysis.assertion_labels import (
                scan_label_placement,
                summarize_labels,
            )
            from lucille.mock.dsl.parser import CutParseError, parse_cut

            cut_text = self.options.cut.read_text(encoding="utf-8")
            labelled, orphan_labels = scan_label_placement(cut_text)
            self.assertions = [a.to_dict() for a in labelled]
            try:
                self.suite = parse_cut(cut_text)
            except CutParseError as exc:
                inventory.status = "fail"
                inventory.summary = f"{self.cut_rel} does not parse: {exc}"
            if self.suite is not None:
                self._list_cases(self.suite)
                self._summarize_inventory(
                    inventory, summarize_labels(labelled), orphan_labels
                )
        inventory.command = (
            f"lu mock collect {self.program_rel} --cut {self.cut_rel} --json"
        )
        self.steps.append(inventory)

    def _list_cases(self, suite: Any) -> None:
        by_case: dict[str, list[dict[str, Any]]] = {}
        for a in self.assertions:
            by_case.setdefault(a["case"], []).append(a)
        for test_case in suite.test_cases:
            # A PROVIDER row's assertions are its template's: the text
            # scan records them under the TESTCASE line's name (#328).
            template = test_case.template_name or test_case.name
            if test_case.template_name:
                self.expanded_names.setdefault(template, []).append(test_case.name)
            self.cases.append(_case_entry(test_case, by_case.get(template, [])))

    def _summarize_inventory(
        self, inventory: Step, counts: dict[str, int], orphan_labels: list[Any]
    ) -> None:
        inventory.details = {
            "labels": counts,
            "orphanLabels": [o.to_dict() for o in orphan_labels],
        }
        inventory.summary = (
            f"{len(self.cases)} test case(s), {counts['total']} assertion(s): "
            f"{counts['intent']} intent, {counts['characterization']} "
            f"characterization, {counts['unlabelled']} unlabelled."
        )
        if orphan_labels:
            # Issue #346: a label in the wrong place used to vanish into the
            # unlabelled count with no hint that it existed at all.
            where = ", ".join(str(o.line) for o in orphan_labels[:10])
            more = "" if len(orphan_labels) <= 10 else ", ..."
            inventory.summary += (
                f" {len(orphan_labels)} INTENT/CHARACTERIZATION label(s) "
                f"cover no assertion ({self.cut_rel} line {where}{more}): put "
                "each directly above its assertions or at the top of the "
                "test case."
            )
        if counts["unlabelled"] or orphan_labels:
            inventory.status = "warn"

    # Case reach, paragraph test mapping, rule citations ------------------

    def link_cases(self) -> None:
        by_name = {p["name"]: p for p in self.paragraphs}
        self._map_reach(by_name)
        if self.program is not None:
            self.boundaries = _boundaries(
                self.program, self.suite.test_cases if self.suite else [], self.cases
            )
        for node in (self.analysis.get("callGraph") or {}).get("nodes") or []:
            paragraph = by_name.get(node["name"])
            if paragraph is not None:
                node["testedBy"] = list(paragraph["reachedBy"])
        self._cite_rules()

    def _map_reach(self, by_name: dict[str, dict[str, Any]]) -> None:
        section_members = (
            _section_members(self.program.ast) if self.program is not None else {}
        )
        for case in self.cases:
            if not case["perform"]:
                continue
            reach = _reach(
                case["perform"],
                case["performThru"],
                self.order,
                self.edges,
                section_members,
            )
            case["reach"] = sorted(reach)
            performed = by_name.get(case["perform"])
            if performed is not None:
                performed["testedBy"].append(case["name"])
            for name in reach:
                if name in by_name and case["name"] not in by_name[name]["reachedBy"]:
                    by_name[name]["reachedBy"].append(case["name"])

    def _cite_rules(self) -> None:
        rules_by_id = {r["id"].upper(): r for r in self.rules if r.get("id")}
        for a in self.assertions:
            if a["label"] != "intent":
                continue
            for rule_id in a["ruleIds"]:
                rule = rules_by_id.get(rule_id)
                if rule is None:
                    continue
                for case_name in self.expanded_names.get(a["case"], [a["case"]]):
                    if case_name not in rule["citedBy"]:
                        rule["citedBy"].append(case_name)

    # 5. Lint -------------------------------------------------------------

    def lint_suite(self) -> None:
        options = self.options
        lint = Step(
            "lint",
            "Check the suite statically",
            command=(f"lu mock lint {self.program_rel} --cut {self.cut_rel}{self.cb}"),
        )
        with _Timer(lint):
            from lucille.mock.engine.checks import run_static_checks

            try:
                checked = run_static_checks(
                    options.program, options.cut, options.copybook_paths or None
                )
                self.lint_problems = list(checked.problems)
                lint.details = {
                    "problems": self.lint_problems,
                    "notes": list(checked.notes),
                }
            except Exception as exc:  # noqa: BLE001 -- reported as the failure
                self.lint_problems = [f"static checks crashed: {exc}"]
                lint.details = {"problems": self.lint_problems}
            headline = [p for p in self.lint_problems if not p.startswith("  ")]
            if headline:
                lint.status = "fail"
                lint.summary = (
                    f"{len(headline)} problem(s): the suite cannot run as is."
                )
            else:
                lint.summary = "No problems: every reachable boundary is mocked."
        self.steps.append(lint)

    # 6. Scenario coverage ------------------------------------------------

    def check_scenarios(self) -> None:
        # This step asks the *automatic* data generator
        # (ProgramFixtureGenerator) whether it alone can construct boundary
        # data that selects each branch arm -- it says nothing about whether
        # the test suite itself reaches that arm. A case written by hand (a
        # MOVE before the PERFORM, or a mock body) routinely covers an arm
        # this step calls "missed"; see the "generated-data gap" finding and
        # the "Measure line coverage" step for what the suite actually ran.
        scenarios = Step(
            "scenarios",
            "Check which branch arms the automatic generator alone can reach",
            command=(
                f"lu mock fixtures {self.program_rel} "
                f"--scenarios {self.options.scenarios}{self.cb}"
            ),
        )
        with _Timer(scenarios):
            if self.options.scenarios == "none":
                scenarios.status = "skipped"
                scenarios.summary = "Skipped (--scenarios none)."
            elif self.program is None:
                scenarios.status = "skipped"
                scenarios.summary = "Skipped: the program did not parse."
            else:
                try:
                    self._generate_scenarios(scenarios)
                except Exception as exc:  # noqa: BLE001 -- reported as the reason
                    scenarios.status = "skipped"
                    scenarios.summary = f"Skipped: fixture generation failed ({exc})."
        self.steps.append(scenarios)

    def _generate_scenarios(self, scenarios: Step) -> None:
        from lucille.cobol.api import ProgramFixtureGenerator

        options = self.options
        bundle = ProgramFixtureGenerator().generate_with_scenarios_from_file(
            str(options.program),
            copybook_paths=options.copybook_paths or None,
            mode=options.scenarios,
            seed=options.seed,
        )
        scenario_coverage = getattr(bundle, "scenario_coverage", None)
        self.scenario_coverage = scenario_coverage
        boundary = bundle.coverage.to_dict() if bundle.coverage else None
        scenarios.details = {
            "scenarioCoverage": scenario_coverage,
            "boundaries": boundary,
            "scenarios": len(bundle.scenarios),
        }
        if not scenario_coverage:
            scenarios.summary = (
                f"{len(bundle.scenarios)} scenario(s) generated (happy path)."
            )
            return
        total = scenario_coverage.get("total_arms", 0)
        missed = scenario_coverage.get("missed", 0)
        scenarios.summary = (
            f"The automatic generator alone can reach {total - missed} "
            f"of {total} branch arm(s); {missed} need a hand-written "
            "case instead (each with a reason) -- this is not the "
            "suite's own coverage, see 'Measure line coverage' for that."
        )
        if missed:
            scenarios.status = "warn"

    # 7/8. Run + coverage -------------------------------------------------

    def run_suite(self) -> None:
        run_step = Step(
            "run",
            "Run the suite under GnuCOBOL",
            command=(
                f"lu mock run {self.program_rel} --cut {self.cut_rel}{self.cb} "
                f"--json-report RUN.json --coverage-json COVERAGE.json"
            ),
        )
        coverage_step = Step("coverage", "Measure line coverage")
        self.coverage_step = coverage_step
        self.run_json = self.options.run_json
        self.coverage_json = self.options.coverage_json
        with _Timer(run_step):
            self._obtain_run(run_step)
            self._load_run(run_step)
            if self.run_report is not None:
                self._match_run(self.run_report)
                self._summarize_run(run_step, self.run_report)
        self.steps.append(run_step)
        with _Timer(coverage_step):
            coverage_step.command = run_step.command
            self._measure_coverage(coverage_step)
        self.steps.append(coverage_step)

    def _obtain_run(self, run_step: Step) -> None:
        """Point `run_json`/`coverage_json` at a saved result, or run."""
        options = self.options
        saved_run = (
            fresh_result(options.cut, options.program, "run", options.copybook_paths)
            if options.execute and options.reuse and not self.lint_problems
            else None
        )
        if saved_run is not None:
            # The natural run -> mutate -> report flow already ran this
            # exact suite: reading its saved result instead of compiling
            # and executing everything again is the whole point (#352).
            self.run_json = saved_run[0]
            saved_coverage = fresh_result(
                options.cut, options.program, "coverage", options.copybook_paths
            )
            self.coverage_json = saved_coverage[0] if saved_coverage else None
            self.reused_note = (
                f" Reused the saved result of `lu mock run` ({saved_run[1]}); "
                "the program, suite and copybooks are unchanged. Pass --rerun "
                "to run again."
            )
            run_step.details["reused"] = str(saved_run[0])
        elif options.execute:
            if self.lint_problems:
                run_step.status = "skipped"
                run_step.summary = "Skipped: lint problems would refuse the run."
            else:
                self._execute_run(run_step)

    def _execute_run(self, run_step: Step) -> None:
        workdir = self._work_dir()
        self.run_json = workdir / "run.json"
        self.coverage_json = workdir / "coverage.json"
        code, output = _run_step(self.options, self.run_json, self.coverage_json)
        run_step.details["output"] = _tail(output)
        run_step.details["exitCode"] = code

    def _load_run(self, run_step: Step) -> None:
        if self.run_json is not None and run_step.status != "skipped":
            self.run_report, error = _load_json(self.run_json)
            if self.run_report is None:
                run_step.status = "fail"
                run_step.summary = (
                    f"No run report: {error}. "
                    + ("See the output below." if self.options.execute else "")
                ).strip()
        elif run_step.status != "skipped":
            run_step.status = "skipped"
            run_step.summary = (
                "Not run: pass --execute (needs Docker) or --run-json "
                "from an earlier `lu mock run --json-report`."
            )

    def _match_run(self, run_report: dict[str, Any]) -> None:
        # Matched by .cut line, then by name in order: TESTCASE names may
        # repeat, and a dict keyed by name let the second result overwrite
        # the first and left a case "not run" (issue #304).
        cases_by_line = {c["line"]: c for c in self.cases if c.get("line")}
        unmatched = list(self.cases)
        for entry in run_report.get("cases") or []:
            matched = cases_by_line.get(entry.get("line"))
            if matched is None or matched not in unmatched:
                matched = next(
                    (c for c in unmatched if c["name"] == entry.get("name")),
                    None,
                )
            if matched is None:
                # No TESTCASE of that name: `run`'s synthetic "lu mock
                # run" entry for a failure before any case started (a compile
                # error). Dropping it read a suite that never compiled as an
                # ok run (issue #260).
                if entry.get("status") in ("failed", "crashed"):
                    self.run_errors.extend(
                        _failure_messages(entry)
                        or [f"{entry.get('name')} {entry.get('status')}"]
                    )
                continue
            unmatched.remove(matched)
            matched["status"] = entry.get("status", "not_run")
            matched["failures"] = entry.get("failures") or []
        for orphan in run_report.get("orphanFailures") or []:
            self.run_errors.append(
                f"case id {orphan.get('caseId')}: {orphan.get('message', '')}"
            )

    def _summarize_run(self, run_step: Step, run_report: dict[str, Any]) -> None:
        cases, run_errors = self.cases, self.run_errors
        summary = run_report.get("summary") or {}
        passed = sum(1 for c in cases if c["status"] == "passed")
        failed = sum(1 for c in cases if c["status"] in ("failed", "crashed"))
        reported = sum(
            n
            for n in (summary.get("casesFailed"), summary.get("casesCrashed"))
            if isinstance(n, int)
        )
        if not run_errors and reported > failed:
            run_errors.append(
                f"the run reports {reported} failed or crashed case(s) that "
                f"match no TESTCASE in {self.cut_rel}"
            )
        run_step.summary = (
            f"{passed} passed, {failed} failed or crashed, "
            f"{sum(1 for c in cases if c['status'] == 'not_run')} not run."
        )
        run_step.summary += self.reused_note
        run_step.details["summary"] = summary
        if run_errors:
            run_step.details["runErrors"] = run_errors
            run_step.summary += f" The run itself failed: {_first_line(run_errors[0])}"
        run_step.status = "ok" if failed == 0 and not run_errors else "fail"

    def _measure_coverage(self, coverage_step: Step) -> None:
        if self.coverage_json is not None:
            self.coverage_report, error = _load_json(self.coverage_json)
            if self.coverage_report is None:
                coverage_step.status = "skipped"
                coverage_step.summary = f"No coverage data: {error}."
        elif self.reused_note:
            coverage_step.status = "skipped"
            coverage_step.summary = (
                "Not measured: the saved `lu mock run` result was not a "
                "--coverage run. Run `lu mock run --coverage` (or report "
                "--execute --rerun) to include it."
            )
        else:
            coverage_step.status = "skipped"
            coverage_step.summary = "Not measured (needs a run with --coverage-json)."
        if self.coverage_report is not None:
            self._coverage_details(coverage_step, self.coverage_report)

    def _coverage_details(
        self, coverage_step: Step, coverage_report: dict[str, Any]
    ) -> None:
        original = coverage_report.get("original") or {}
        uncovered = [
            entry["line"]
            for entry in original.get("lines") or []
            if not entry.get("covered")
        ]
        coverage_step.details = {
            "percentage": original.get("percentage"),
            "covered": original.get("totalCovered"),
            "executable": original.get("totalExecutable"),
            "uncoveredLines": uncovered,
        }
        coverage_step.summary = (
            f"{original.get('percentage', 0):.2f}% of {self.program_rel}'s "
            f"executable lines ran ({original.get('totalCovered')}/"
            f"{original.get('totalExecutable')})."
        )
        if uncovered:
            coverage_step.status = "warn"

    # 9. Mutation ---------------------------------------------------------

    def measure_mutation(self) -> None:
        mutation_step = Step(
            "mutation",
            "Test the tests with mutation",
            command=(
                f"lu mock mutate {self.program_rel} --cut {self.cut_rel}"
                f"{self.cb} --json-report MUTATION.json"
            ),
        )
        self.mutation_step = mutation_step
        self.mutation_json = self.options.mutation_json
        with _Timer(mutation_step):
            self._obtain_mutation(mutation_step)
            self._load_mutation(mutation_step)
            if self.mutation_report is not None:
                self._score_mutation(mutation_step, self.mutation_report)
        self.steps.append(mutation_step)

    def _obtain_mutation(self, mutation_step: Step) -> None:
        options = self.options
        saved_mutation = (
            fresh_result(
                options.cut, options.program, "mutation", options.copybook_paths
            )
            if options.mutate and options.reuse and not self.lint_problems
            else None
        )
        if saved_mutation is not None:
            self.mutation_json = saved_mutation[0]
            self.mutation_reused = (
                " Reused the saved result of `lu mock mutate` "
                f"({saved_mutation[1]}); pass --rerun to mutate again."
            )
            mutation_step.details["reused"] = str(saved_mutation[0])
        elif options.mutate:
            if self.lint_problems:
                mutation_step.status = "skipped"
                mutation_step.summary = "Skipped: lint problems."
            else:
                self._execute_mutation(mutation_step)

    def _execute_mutation(self, mutation_step: Step) -> None:
        self.mutation_json = self._work_dir() / "mutation.json"
        code, output = _mutate_step(self.options, self.mutation_json)
        mutation_step.details["output"] = _tail(output)
        mutation_step.details["exitCode"] = code

    def _load_mutation(self, mutation_step: Step) -> None:
        if self.mutation_json is not None and mutation_step.status != "skipped":
            self.mutation_report, error = _load_json(self.mutation_json)
            if self.mutation_report is None and self.options.mutate:
                # `mutate` exits early without a report for a reason it
                # prints (no mutable statements, a red baseline run):
                # surface that reason instead of a missing-file message.
                output = str(mutation_step.details.get("output", "")).strip()
                reason = output.splitlines()[-1] if output else error
                mutation_step.status = "skipped"
                mutation_step.summary = f"No mutation score: {reason}"
            elif self.mutation_report is None:
                mutation_step.status = "fail"
                mutation_step.summary = f"No mutation report: {error}."
        elif mutation_step.status != "skipped":
            mutation_step.status = "skipped"
            mutation_step.summary = (
                "Not run: pass --mutate (needs Docker) or --mutation-json."
            )

    def _score_mutation(
        self, mutation_step: Step, mutation_report: dict[str, Any]
    ) -> None:
        totals = mutation_report.get("totals") or {}
        # `mutate --json-report` writes the score as a 0..1 fraction; the
        # report (and --mutation-threshold) speaks percent.
        raw_score = mutation_report.get("score")
        exact = _exact_mutation_percent(totals, raw_score)
        # Truncated, not rounded, for display: 79.96% must never read as
        # 80.0% next to a threshold of 80 (issue #282).
        score = None if exact is None else math.floor(exact * 10) / 10.0
        mutation_report["scorePercent"] = score
        # Compared exactly, the way `mutate --fail-under` compares
        # (`MutationOutcome.score_below`), so the report and the CI gate
        # never disagree about the same mutants. A score that left mutants
        # unevaluated (the toolchain failed under them) covers fewer mutants
        # than were generated, so it can neither pass nor fail the threshold
        # (issue #347).
        errors = totals.get("errors")
        unevaluated = errors if type(errors) is int and errors > 0 else 0
        self.mutation_passes = (
            exact is not None
            and not unevaluated
            and exact >= Fraction(str(self.options.mutation_threshold))
        )
        survivors = [
            m
            for m in mutation_report.get("mutants") or []
            if m.get("status") == "survived"
        ]
        mutation_step.details = {
            "score": score,
            "totals": totals,
            "survivors": survivors,
            "threshold": self.options.mutation_threshold,
        }
        score_text = "n/a" if score is None else f"{score:.1f}%"
        mutation_step.summary = (
            f"Mutation score {score_text}: {totals.get('killed', 0)} killed, "
            f"{totals.get('survived', 0)} survived of "
            f"{totals.get('generated', 0)}."
        )
        _mutation_notes(mutation_step, totals, mutation_report)
        mutation_step.summary += self.mutation_reused
        if unevaluated:
            mutation_step.summary += (
                f" INCOMPLETE: {unevaluated} mutant(s) could not be "
                "evaluated (the Docker toolchain failed), so this is not "
                "the suite's score; re-run once Docker is healthy."
            )
            mutation_step.details["unevaluated"] = unevaluated
        if not self.mutation_passes:
            mutation_step.status = "warn"

    # 10. Dialect risk ----------------------------------------------------

    def flag_dialect(self) -> None:
        dialect = Step("dialect", "Flag GnuCOBOL vs IBM COBOL differences")
        with _Timer(dialect):
            if self.program is None:
                dialect.status = "skipped"
                dialect.summary = "Skipped: the program did not parse."
            else:
                self._find_risks(dialect, self.program)
        self.steps.append(dialect)

    def _find_risks(self, dialect: Step, program: _Program) -> None:
        from lucille.mock.analysis.dialect_risk import (
            BLOCKING_SEVERITIES,
            apply_dialect_filter,
            find_dialect_risks,
        )

        raw_found = find_dialect_risks(
            program.ast, program.original_lines, program.line_map
        )
        active_dialect = self._resolved_dialect()
        found, neutralized = apply_dialect_filter(raw_found, active_dialect)
        risks = [r.to_dict() for r in found]
        self.risks = risks
        blocking = [r for r in risks if r["severity"] in BLOCKING_SEVERITIES]
        for case in self.cases:
            reach = set(case["reach"])
            case["risks"] = [r for r in risks if r["paragraph"] in reach]
        for paragraph in self.paragraphs:
            paragraph["risks"] = sum(
                1 for r in risks if r["paragraph"] == paragraph["name"]
            )
        dialect.summary = (
            f"{len(risks)} risk(s): {len(blocking)} high/medium, "
            f"{len(risks) - len(blocking)} low."
        )
        dialect.details = {"heuristic": True}
        if active_dialect is not None:
            dialect.details["dialect"] = active_dialect.to_dict()
            dialect.details["neutralizedByDialect"] = [r.to_dict() for r in neutralized]
        if blocking:
            dialect.status = "warn"

    def _resolved_dialect(self) -> Any | None:
        if self.options.dialect is not None:
            return self.options.dialect
        from lucille.mock.project.config import ConfigError, load_config

        try:
            return load_config(self.options.cut.parent).dialect
        except ConfigError:
            return None

    # 11. Verdict ---------------------------------------------------------

    def decide_levels(self) -> None:
        verdict = Step("verdict", "Decide what each test proves")
        self.verdict_step = verdict
        mutation_ok = self.mutation_report is not None and self.mutation_passes
        with _Timer(verdict):
            for case in self.cases:
                if self.lint_problems:
                    case["level"] = None
                    case["levelReason"] = "The suite does not pass the static gate."
                    continue
                _case_level(case, mutation_ok, self.program is not None)
            l4_levels = self._apply_l4_oracle()
            active_levels = (*LEVELS, "L4") if l4_levels else LEVELS
            counts = {
                level: sum(1 for c in self.cases if c["level"] == level)
                for level in active_levels
            }
            counts["none"] = sum(1 for c in self.cases if c["level"] is None)
            verdict.details = {"levels": counts}
            verdict.summary = ", ".join(
                f"{level} {LEVEL_TITLES[level]}: {counts[level]}"
                for level in active_levels
            )
        self.steps.append(verdict)

    def _apply_l4_oracle(self) -> bool:
        if self.options.mainframe_output is None:
            return False
        from lucille.mock.report.l4_oracle import compare_mainframe_artifacts

        l4_step = Step("l4", "Compare against z/OS mainframe output")
        with _Timer(l4_step):
            result = compare_mainframe_artifacts(
                self.options.mainframe_output, self.cases
            )
            promoted = 0
            for case in self.cases:
                if (
                    case.get("status") == "passed"
                    and case.get("name") in result.confirmed_cases
                    and not self.lint_problems
                ):
                    case["level"] = "L4"
                    # The report has no local output datasets to hand the
                    # oracle, so the confirmation is the case's own result
                    # in the spool and nothing more; it says so.
                    case["levelReason"] = (
                        "Mainframe-confirmed: the case passed in the z/OS "
                        "spool as it did here. Output datasets were not "
                        "compared."
                    )
                    promoted += 1
            l4_step.details = result.to_dict()
            if result.errors or result.divergences or result.dataset_diffs:
                l4_step.status = "warn"
            l4_step.summary = (
                f"{promoted} case(s) promoted to L4 from "
                f"{len(result.spool_files)} spool file(s), "
                f"{len(result.divergences)} divergence(s), "
                f"{len(result.dataset_diffs)} dataset diff(s). "
                + (
                    f"{result.compared_datasets} output dataset(s) compared."
                    if result.datasets_requested
                    else "Output datasets were not compared: the confirmation "
                    "rests on the spool's case results alone."
                )
            )
        self.steps.append(l4_step)
        return True

    # The document --------------------------------------------------------

    def findings(self) -> list[dict[str, Any]]:
        assert self.coverage_step is not None and self.mutation_step is not None
        return _findings(
            cases=self.cases,
            assertions=self.assertions,
            paragraphs=self.paragraphs,
            rules=self.rules,
            rules_available=self.rules_available,
            lint_problems=self.lint_problems,
            run_errors=self.run_errors,
            risks=self.risks,
            coverage=self.coverage_step.details if self.coverage_report else None,
            mutation=self.mutation_step.details if self.mutation_report else None,
            scenario_coverage=self.scenario_coverage,
            program_lines=self.program.original_lines if self.program else [],
        )

    def document(
        self,
        findings: list[dict[str, Any]],
        journal_entries: list[dict[str, Any]],
        journal_problems: list[str],
    ) -> dict[str, Any]:
        options, program, suite = self.options, self.program, self.suite
        return {
            "version": REPORT_VERSION,
            "generatedAt": _now(),
            "program": {
                "file": str(options.program),
                "name": self.flow.get("program_name") or options.program.stem,
                "lines": len(program.original_lines) if program else None,
                "copybookPaths": list(options.copybook_paths),
            },
            "cut": {
                "file": str(options.cut),
                "suite": suite.name if suite else None,
            },
            "steps": [s.to_dict() for s in self.steps],
            "paragraphs": self.paragraphs,
            "rules": self.rules,
            "rulesAvailable": self.rules_available,
            "analysis": self.analysis,
            "boundaries": self.boundaries,
            "cases": self.cases,
            "assertions": self.assertions,
            "dialectRisks": self.risks,
            "findings": findings,
            "journal": journal_entries,
            "journalProblems": journal_problems,
            "summary": self._summary(findings),
        }

    def _summary(self, findings: list[dict[str, Any]]) -> dict[str, Any]:
        assert self.coverage_step is not None and self.mutation_step is not None
        assert self.verdict_step is not None
        cases, assertions = self.cases, self.assertions
        total_assertions = len(assertions)
        intent = sum(1 for a in assertions if a["label"] == "intent")
        mutation_report = self.mutation_report
        return {
            "cases": len(cases),
            "passed": sum(1 for c in cases if c["status"] == "passed"),
            "failed": sum(1 for c in cases if c["status"] in ("failed", "crashed")),
            "notRun": sum(1 for c in cases if c["status"] == "not_run"),
            # The run failed before its cases started (issue #260).
            "runFailed": bool(self.run_errors),
            "levels": self.verdict_step.details["levels"],
            "assertions": total_assertions,
            "intentShare": (
                round(100.0 * intent / total_assertions, 1)
                if total_assertions
                else None
            ),
            "coverage": (
                (self.coverage_step.details or {}).get("percentage")
                if self.coverage_report
                else None
            ),
            "mutationScore": (
                mutation_report.get("scorePercent") if mutation_report else None
            ),
            "mutationThreshold": self.options.mutation_threshold,
            # Mutants the toolchain failed under (issue #347): when > 0 the
            # score above covers fewer mutants than were generated.
            "mutationUnevaluated": self.mutation_step.details.get("unevaluated", 0),
            "findings": {
                sev: sum(1 for f in findings if f["severity"] == sev)
                for sev in ("high", "medium", "low", "info")
            },
        }


def build_report(options: ReportOptions) -> dict[str, Any]:
    """Run every step of the test report in order and return the document."""
    build = _ReportBuild(options)
    try:
        return _build(build)
    finally:
        if build.workdir is not None:
            shutil.rmtree(build.workdir, ignore_errors=True)


def _build(build: _ReportBuild) -> dict[str, Any]:
    options = build.options
    build.check_environment()
    build.understand_program()
    build.extract_rules()
    build.analyze_program()
    build.inventory_suite()
    build.link_cases()
    build.lint_suite()
    build.check_scenarios()
    build.run_suite()
    build.measure_mutation()
    build.flag_dialect()
    build.decide_levels()
    findings = build.findings()
    assert build.verdict_step is not None
    build.verdict_step.summary += f". {len(findings)} finding(s)."
    journal_entries: list[dict[str, Any]] = []
    journal_problems: list[str] = []
    if options.journal is not None:
        from lucille.mock.report.journal import read_journal

        journal_entries, journal_problems = read_journal(options.journal)
    return build.document(findings, journal_entries, journal_problems)


def _count(n: int, noun: str) -> str:
    """`1 branch`, `3 branches` -- instead of `branch(es)`."""
    if n == 1:
        return f"1 {noun}"
    plural = noun + ("es" if noun.endswith(("s", "sh", "ch", "x")) else "s")
    return f"{n} {plural}"


_ARM_PREFIX_RE = re.compile(r"^[A-Z-]+@\d+(?::\d+)?(?:/[A-Z0-9_#-]+)?:\s*")
# The scenario planner's miss reasons, as (pattern, plain sentence).
_ARM_REASONS = (
    (
        re.compile(r"field not boundary-fed:\s*(.+)$"),
        "it tests {0}, which no mocked file, call or database read sets",
    ),
    (
        re.compile(r"unresolvable EVALUATE subject:\s*(.+)$"),
        "it evaluates {0}, which the generator cannot set",
    ),
    (
        re.compile(r"unresolvable operand\(s\) in comparison:\s*(.+?)\s*/\s*(.+)$"),
        "it compares {0} with {1}, which the generator cannot set",
    ),
    (
        re.compile(
            r"comparison between two resolved fields not supported[^:]*:\s*(.+?)\s+vs\s+(.+)$"
        ),
        "it compares two fields ({0} and {1}), which the generator cannot pair up",
    ),
)


def _plain_arm_reason(reason: str | None) -> str:
    """The scenario planner's miss reason, minus its internal arm key
    (`IF@24/ELSE: `), with its one cryptic phrase spelled out."""
    if not reason:
        return "no reason given"
    text = _ARM_PREFIX_RE.sub("", reason)
    for pattern, sentence in _ARM_REASONS:
        match = pattern.match(text)
        if match:
            return sentence.format(*match.groups())
    return text


def _append_finding(
    findings: list[dict[str, Any]],
    severity: str,
    category: str,
    title: str,
    detail: str = "",
    **extra: Any,
) -> None:
    findings.append(
        {
            "severity": severity,
            "category": category,
            "title": title,
            "detail": detail,
            **extra,
        }
    )


def _case_findings(
    findings: list[dict[str, Any]],
    cases: list[dict[str, Any]],
    assertions: list[dict[str, Any]],
) -> None:
    label_by_line = {a["line"]: a for a in assertions}
    for case in cases:
        if case["status"] == "crashed":
            _append_finding(
                findings,
                "high",
                "test-failure",
                f"“{case['name']}” crashed",
                case=case["name"],
                line=case["line"],
            )
        for failure in case["failures"]:
            assertion = label_by_line.get(failure.get("line"))
            expected, actual = failure.get("expected"), failure.get("actual")
            values = (
                f"expected {expected}, the program produced {actual}"
                if expected is not None
                else failure.get("message", "")
            )
            if assertion is not None and assertion["label"] == "intent":
                _append_finding(
                    findings,
                    "high",
                    "suspected-bug",
                    f"Possible program bug in “{case['name']}”",
                    f"{values}. The expected value comes from the program's intent "
                    f"({assertion['note'] or 'labelled INTENT'}), so the program, "
                    f"not the test, is the likelier culprit.",
                    case=case["name"],
                    line=failure.get("line"),
                )
            else:
                _append_finding(
                    findings,
                    "high",
                    "test-failure",
                    f"“{case['name']}” fails",
                    values,
                    case=case["name"],
                    line=failure.get("line"),
                )
        if case["status"] == "passed" and case["assertions"]["total"] == 0:
            _append_finding(
                findings,
                "medium",
                "no-assertion",
                f"“{case['name']}” asserts nothing",
                "It passes as long as the paragraph runs. Add an EXPECT on what "
                "it writes or a VERIFY on what it calls.",
                case=case["name"],
                line=case["line"],
            )


def _mutation_findings(
    findings: list[dict[str, Any]], mutation: dict[str, Any] | None
) -> None:
    if not mutation:
        return
    for mutant in mutation.get("survivors") or []:
        line = mutant.get("line")
        if mutant.get("hint"):
            _append_finding(
                findings,
                "medium",
                "untestable-mutant",
                f"The test data cannot expose a change at line {line}",
                f"{mutant.get('description') or mutant.get('operator')}: "
                f"{mutant['hint']}",
                line=line,
            )
            continue
        _append_finding(
            findings,
            "medium",
            "missing-assertion",
            f"No test notices a change at line {line}",
            f"{mutant.get('description') or mutant.get('operator')}: "
            f"`{(mutant.get('original') or '').strip()}` became "
            f"`{(mutant.get('mutated') or '').strip()}` and every test still "
            f"passed.",
            line=line,
        )


def _structure_findings(
    findings: list[dict[str, Any]],
    paragraphs: list[dict[str, Any]],
    cases: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    rules_available: bool,
    assertions: list[dict[str, Any]],
) -> None:
    for p in paragraphs:
        if p["unreachable"]:
            _append_finding(
                findings,
                "low",
                "dead-code",
                f"{p['name']} is never performed",
                "No test is needed; it is likely dead code worth removing.",
                line=p["line"],
            )
        elif not p["reachedBy"] and cases and not p.get("isLeadingSentences"):
            _append_finding(
                findings,
                "medium",
                "untested-paragraph",
                f"No test reaches {p['name']}",
                "Add a TESTCASE that PERFORMs it (or a paragraph that performs it).",
                line=p["line"],
            )
    if rules_available:
        for rule in rules:
            if not rule["citedBy"]:
                _append_finding(
                    findings,
                    "low",
                    "rule-without-intent",
                    f"{rule['id']} ({rule['kind']} in {rule['procedure']}) has no intent assertion",
                    f"{rule['condition'] or ''}. Cite it in an `*> INTENT: {rule['id']} ...` "
                    f"label above the EXPECT that checks it.",
                    line=rule["line"],
                )
    unlabelled = [a for a in assertions if a["label"] is None]
    if unlabelled:
        _append_finding(
            findings,
            "low",
            "unlabelled",
            (
                f"{_count(len(unlabelled), 'check')} "
                f"{'does' if len(unlabelled) == 1 else 'do'} not say where "
                "the expected value came from"
            ),
            "Label each with `*> INTENT: ...` (derived from a rule or the "
            "developer) or `*> CHARACTERIZATION: ...` (recorded from a run).",
        )


def _arm_line(arm: dict[str, Any]) -> int | None:
    origin = arm.get("origin") or {}
    if origin.get("line") is not None:
        line: int = origin["line"]
        return line
    # No copybook expansion happened, so the arm_key's own line
    # already counts lines in this file -- see stamp_arm_origins.
    match = re.match(r".*@(\d+):", arm.get("arm_key") or "")
    return int(match.group(1)) if match else None


def _describe_arm(arm: dict[str, Any], line: int | None) -> str:
    # "<PARAGRAPH> line N (ELSE arm)" instead of the raw
    # "PARAGRAPH@expanded-line:col/ARM" key, which is internal
    # bookkeeping syntax, not something to read off a line.
    arm_id = (arm.get("arm_key") or "").rsplit("/", 1)[-1] or "?"
    where = f"line {line}" if line is not None else "an unknown line"
    return f"{arm.get('parent_proc') or '?'} {where} ({arm_id} branch)"


def _scenario_findings(
    findings: list[dict[str, Any]],
    scenario_coverage: dict[str, Any] | None,
    coverage: dict[str, Any] | None,
) -> None:
    if not scenario_coverage:
        return
    # "missed" here means the *automatic* generator alone could not
    # construct data for the arm -- not that no test reaches it. Cross
    # check each arm's real line against the suite's own line coverage
    # (when available) before calling it a gap: a hand-written case
    # (a MOVE before the PERFORM, or a mock body) routinely reaches an
    # arm this generator cannot drive on its own, and that is not
    # something to flag as unfinished.
    uncovered_lines = set((coverage or {}).get("uncoveredLines") or [])
    still_gap: list[tuple[dict[str, Any], int | None]] = []
    hand_covered: list[tuple[dict[str, Any], int | None]] = []
    for arm in scenario_coverage.get("details") or []:
        if arm.get("status") != "missed":
            continue
        arm_line = _arm_line(arm)
        if coverage and arm_line is not None and arm_line not in uncovered_lines:
            hand_covered.append((arm, arm_line))
        else:
            still_gap.append((arm, arm_line))

    # One finding for the whole suite: each listed arm is one line of
    # its detail, so a program with dozens of unreachable arms does
    # not bury the findings that need action.
    if still_gap:
        total = scenario_coverage.get("total_arms") or len(still_gap)
        items = [
            f"{_describe_arm(arm, line)}: {_plain_arm_reason(arm.get('reason'))}"
            for arm, line in still_gap
        ]
        shown = "; ".join(items[:8])
        more = f"; and {len(still_gap) - 8} more" if len(still_gap) > 8 else ""
        if coverage:
            title = (
                f"{_count(len(still_gap), 'branch')} of {total} never ran: "
                "no test reaches them and the automatic generator cannot either"
            )
        else:
            # Without a coverage run there is no telling whether the
            # suite's own cases reach these arms -- say so instead of
            # claiming they are untested.
            title = (
                f"The automatic generator cannot reach "
                f"{_count(len(still_gap), 'branch')} of {total}; "
                "run with coverage to see whether your tests do"
            )
        _append_finding(
            findings,
            "info",
            "scenario-gap",
            title,
            f"{shown}{more}. Set these branches up by hand in the test case "
            "(MOVE before the PERFORM, or a mock body).",
            items=items,
        )
    if hand_covered and coverage:
        items = [_describe_arm(arm, line) for arm, line in hand_covered]
        shown = "; ".join(items[:8])
        more = f"; and {len(hand_covered) - 8} more" if len(hand_covered) > 8 else ""
        _append_finding(
            findings,
            "info",
            "scenario-gap-covered-by-hand",
            f"{_count(len(hand_covered), 'branch')} the automatic generator "
            "can't reach are covered by your own test cases",
            f"{shown}{more}. Nothing to do here -- listed so the count "
            "above doesn't read as unfinished work.",
            items=items,
        )


def _findings(
    *,
    cases: list[dict[str, Any]],
    assertions: list[dict[str, Any]],
    paragraphs: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    rules_available: bool,
    lint_problems: list[str],
    run_errors: Sequence[str] = (),
    risks: list[dict[str, Any]],
    coverage: dict[str, Any] | None,
    mutation: dict[str, Any] | None,
    scenario_coverage: dict[str, Any] | None,
    program_lines: list[str],
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for problem in lint_problems:
        if not problem.startswith("  "):
            _append_finding(
                findings,
                "high",
                "refused",
                "The suite is refused before it can run",
                problem,
            )
    for error in run_errors[:1]:
        _append_finding(
            findings,
            "high",
            "run-failure",
            "The suite did not run: it failed before its test cases started",
            error.strip(),
        )
    _case_findings(findings, cases, assertions)
    _mutation_findings(findings, mutation)
    _structure_findings(findings, paragraphs, cases, rules, rules_available, assertions)
    for risk in risks:
        if risk["severity"] in ("high", "medium"):
            _append_finding(
                findings,
                risk["severity"],
                "dialect",
                f"{risk['code'].replace('_', ' ').title()} at line {risk['line'] or '(copybook)'}",
                f"{risk['message']} ({risk['detail']})",
                line=risk["line"],
            )
    if coverage and coverage.get("uncoveredLines"):
        lines = coverage["uncoveredLines"]
        shown = ", ".join(str(n) for n in lines[:12])
        _append_finding(
            findings,
            "low",
            "coverage",
            f"{len(lines)} executable line(s) never ran",
            f"Lines {shown}{'…' if len(lines) > 12 else ''}.",
        )
    _scenario_findings(findings, scenario_coverage, coverage)
    findings.sort(key=lambda f: (_SEVERITY_RANK[f["severity"]], f.get("line") or 0))
    return findings
