"""The map's "Unit test with mocks" panel: list a COBOL program's
dependencies and generate a `.cut` suite with the ones picked kept real.

Both run `lu mock` as a child process (`lu mock dependencies --json`,
`lu mock generate --json`): `lucille.workspace` does not import
`lucille.mock` (`.importlinter`), and a child keeps a slow or crashing
generate away from the server. Only a COBOL program on the map can be
asked for, every id picked is checked against a fresh dependency list, and
one mock command runs at a time
(design/mock/2026-11-26-floorplan-mock-picker-design.md).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.core.lines import split_source_lines
from lucille.scan import api as scan_api
from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.agents import lucille_command, where

#: Seconds a dependency list / a generate / a run may take.
LIST_TIMEOUT = 120
GENERATE_TIMEOUT = 600
RUN_TIMEOUT = 300
SCENARIOS = ("happy", "branches", "all")

_SUITE_RE = re.compile(
    r"""^\s*(?:TESTSUITE|SUITE)\s+(?:"([^"]+)"|'([^']+)'|(\S.*))$""",
    re.IGNORECASE,
)
_PROGRAM_RE = re.compile(
    r"""^\s*PROGRAM\s+(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.IGNORECASE,
)
_CASE_RE = re.compile(r"^\s*(?:TESTCASE|TEST)\b", re.IGNORECASE)
_MOCK_RE = re.compile(
    r"""^\s*MOCK\s+([A-Z0-9-]+)(?:\s+(?:"([^"]+)"|'([^']+)'|([A-Z0-9@#$_.-]+)))?""",
    re.IGNORECASE,
)

_RUNNING = threading.Lock()


class MockError(Exception):
    """A request the panel cannot serve; its text is shown as is."""


def programs(graph: dict[str, Any]) -> set[str]:
    """The paths of the COBOL programs on the map: the files the scan
    classed as a COBOL program (``kind``)."""
    return {
        str(f["p"])
        for f in saved.as_list(graph.get("files"))
        if isinstance(f, dict)
        and f.get("l") == "COBOL"
        and f.get("kind") == "program"
        and isinstance(f.get("p"), str)
    }


def copybook_dirs(graph: dict[str, Any], program: str) -> list[str]:
    """The folders of the copybooks *program* COPYs, as the map found
    them: passed as ``--extra-copybook-path`` so the child finds what the
    scan found (a program's own folder is not searched by default)."""
    dirs: dict[str, None] = {}
    kinds = {
        str(f.get("p")): f.get("kind")
        for f in saved.as_list(graph.get("files"))
        if isinstance(f, dict)
    }
    for link in saved.as_list(graph.get("links")):
        if (
            isinstance(link, dict)
            and link.get("k") == "import"
            and link.get("a") == f"f:{program}"
            and str(link.get("b", "")).startswith("f:")
            # a BMS map or a PROC is imported too, but holds no copybook
            and kinds.get(str(link["b"])[2:], "copybook") == "copybook"
        ):
            folder = PurePosixPath(str(link["b"])[2:]).parent.as_posix()
            if _inside(folder):
                dirs.setdefault(folder, None)
    return list(dirs)


def _inside(path: str) -> bool:
    pure = PurePosixPath(path)
    return not pure.is_absolute() and ".." not in pure.parts and ":" not in path


def _checked_program(graph: dict[str, Any], body: dict[str, Any]) -> str:
    program = str(body.get("program") or "")
    if not program or not _inside(program) or program not in programs(graph):
        raise MockError(f"{program or 'that'} is not a COBOL program on this map")
    return program


def _extra(dirs: list[str]) -> list[str]:
    return [arg for folder in dirs for arg in ("--extra-copybook-path", folder)]


def shown(argv: list[str]) -> str:
    """*argv* (after the lucille executable) as one command to copy."""
    return "lu " + shlex.join(argv)


def _run(repo: Path, argv: list[str], timeout: int) -> tuple[int, dict[str, Any]]:
    """Run ``lu <argv>`` in *repo*: (exit code, its JSON document)."""
    if not _RUNNING.acquire(blocking=False):
        raise MockError("Another mock command is running; try again when it ends.")
    try:
        child = subprocess.run(
            [*lucille_command(repo), *argv],
            cwd=repo,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise MockError(
            f"lu mock took longer than {timeout} s and was stopped"
        ) from exc
    except OSError as exc:
        raise MockError(f"lucille could not be started: {exc}") from exc
    finally:
        _RUNNING.release()
    try:
        document = json.loads(child.stdout)
    except ValueError:
        said = (child.stderr or child.stdout).strip()[-2000:]
        raise MockError(
            said or f"lu mock exited with code {child.returncode}"
        ) from None
    if not isinstance(document, dict):
        raise MockError("lu mock answered something other than a JSON object")
    return child.returncode, document


def dependencies(
    repo: Path, graph: dict[str, Any], body: dict[str, Any]
) -> dict[str, Any]:
    """``lu mock dependencies --json`` for a program on the map, with the
    ids of the dependencies that can be kept real (``realable``)."""
    program = _checked_program(graph, body)
    return _dependencies(repo, program, copybook_dirs(graph, program))


def _dependencies(repo: Path, program: str, dirs: list[str]) -> dict[str, Any]:
    argv = ["mock", "dependencies", program, *_extra(dirs)]
    _code, document = _run(repo, [*argv, "--json"], LIST_TIMEOUT)
    if document.get("error"):
        raise MockError(str(document["error"]))
    document["realable"] = [
        d["id"]
        for d in saved.as_list(document.get("dependencies"))
        if isinstance(d, dict) and not saved.as_dict(d.get("real")).get("reason")
    ]
    return document


def _generate_argv(
    document: dict[str, Any],
    program: str,
    dirs: list[str],
    real: list[str],
    scenarios: str = "happy",
    force: bool = False,
) -> list[str]:
    folder = PurePosixPath(program).parent
    by_id = {
        d["id"]: d
        for d in saved.as_list(document.get("dependencies"))
        if isinstance(d, dict) and isinstance(d.get("id"), str)
    }
    argv = ["mock", "generate", program, *_extra(dirs)]
    if scenarios != "happy":
        argv += ["--scenarios", scenarios]
    for ident in real:
        entry = by_id[ident]
        source = saved.as_dict(entry.get("real")).get("source")
        if entry.get("kind") == "call" and isinstance(source, str):
            argv += ["--real", (folder / source).as_posix()]
        elif entry.get("kind") == "file":
            argv += ["--real-file", str(entry.get("name"))]
    if force:
        argv.append("--force")
    return argv


def generate(repo: Path, graph: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """``lu mock generate --json`` with the picked ids kept real (every
    other dependency mocked): where the ``.cut`` went, its case count and
    the messages, or ``exists`` when the suite is there already."""
    program = _checked_program(graph, body)
    scenarios = str(body.get("scenarios") or "happy")
    if scenarios not in SCENARIOS:
        raise MockError(f"scenarios must be one of {', '.join(SCENARIOS)}")
    picked = body.get("real")
    if picked is None:
        picked = []
    if not isinstance(picked, list) or not all(isinstance(x, str) for x in picked):
        raise MockError("real must be a list of dependency ids")
    dirs = copybook_dirs(graph, program)
    listed = _dependencies(repo, program, dirs)
    allowed = set(listed["realable"])
    wrong = sorted(set(picked) - allowed)
    if wrong:
        raise MockError(
            f"cannot keep {', '.join(wrong)} real: not a dependency of {program} "
            "that can run for real"
        )
    real = [ident for ident in listed["realable"] if ident in set(picked)]
    argv = _generate_argv(
        listed, program, dirs, real, scenarios, bool(body.get("force"))
    )
    code, document = _run(repo, [*argv, "--json"], GENERATE_TIMEOUT)
    problems = [
        str(p.get("message"))
        for p in saved.as_list(document.get("problems"))
        if isinstance(p, dict) and p.get("message")
    ]
    answer: dict[str, Any] = {
        "ok": code == 0 and bool(document.get("ok", True)),
        "command": shown(argv),
        "cutFile": _relative(document.get("cutFile"), repo),
        "testCases": document.get("testCases"),
        "dataFiles": [
            _relative(p, repo) for p in saved.as_list(document.get("dataFiles"))
        ],
        "messages": [str(m) for m in saved.as_list(document.get("messages"))],
        "problems": problems,
    }
    if answer["ok"] and answer["cutFile"]:
        answer["lint"] = shown(
            ["mock", "lint", program, "--cut", answer["cutFile"], *_extra(dirs)]
        )
    if not answer["ok"] and any("already exists" in p for p in problems):
        answer["exists"] = True
    return answer


def _relative(path: object, repo: Path) -> str | None:
    """A path the child printed (relative to *repo*, its cwd, or absolute)
    as the page shows it: relative to the repository when inside it."""
    if not isinstance(path, str) or not path:
        return None
    return where(repo, repo / path)


def _toolchain_status() -> tuple[bool, str]:
    """Check whether a local GnuCOBOL or Docker mock toolchain is available."""
    if shutil.which("cobc"):
        return True, "GnuCOBOL (cobc) detected on PATH"
    if os.environ.get("LUCILLE_MOCK_GNUCOBOL_HOME"):
        return True, "GnuCOBOL configured via LUCILLE_MOCK_GNUCOBOL_HOME"
    if shutil.which("docker"):
        return True, "Docker detected on PATH (fallback toolchain)"
    return (
        False,
        "Neither cobc (GnuCOBOL 3.2+) nor docker found on PATH; "
        "run 'lu mock setup' to install GnuCOBOL",
    )


def _parse_cut_metadata(
    text: str, fallback_name: str
) -> tuple[str, str, int, list[str]]:
    """Parse suite name, declared PROGRAM, TESTCASE count, and MOCK boundaries."""
    suite_name = ""
    declared_program = ""
    cases = 0
    boundaries: set[str] = set()
    for raw in split_source_lines(text):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("*", "#")):
            continue
        if not suite_name and (m := _SUITE_RE.match(raw)):
            suite_name = (m.group(1) or m.group(2) or m.group(3) or "").strip()
            continue
        if not declared_program and (m := _PROGRAM_RE.match(raw)):
            declared_program = (m.group(1) or m.group(2) or m.group(3) or "").strip()
            continue
        if _CASE_RE.match(raw):
            cases += 1
            continue
        if (m := _MOCK_RE.match(raw)) is not None:
            kind = m.group(1).upper()
            target = (m.group(2) or m.group(3) or m.group(4) or "").strip()
            boundaries.add(f"{kind} {target}" if target else kind)
    return suite_name or fallback_name, declared_program, cases, sorted(boundaries)


def _program_index(
    graph: dict[str, Any],
) -> tuple[set[str], dict[str, list[str]], dict[str, str]]:
    """COBOL program paths, upper-name -> paths, and path -> display name."""
    paths: set[str] = set()
    by_name: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for entry in saved.as_list(graph.get("files")):
        if not isinstance(entry, dict):
            continue
        if entry.get("l") != "COBOL" or entry.get("kind") != "program":
            continue
        path = entry.get("p")
        if not isinstance(path, str) or not path:
            continue
        paths.add(path)
        stem = PurePosixPath(path).stem.upper()
        member = str(entry.get("name") or stem).strip().upper() or stem
        names[path] = member
        by_name.setdefault(member, []).append(path)
        if stem != member:
            by_name.setdefault(stem, []).append(path)
    return paths, by_name, names


def _nearest_candidate(cut_rel: str, candidates: list[str]) -> str:
    cut_parts = PurePosixPath(cut_rel).parent.parts

    def score(path: str) -> tuple[int, str]:
        cand_parts = PurePosixPath(path).parent.parts
        shared = 0
        for left, right in zip(cut_parts, cand_parts, strict=False):
            if left != right:
                break
            shared += 1
        return (-shared, path)

    return min(candidates, key=score)


def _resolve_suite_program(
    repo: Path,
    cut_rel: str,
    declared: str,
    prog_paths: set[str],
    by_name: dict[str, list[str]],
    names: dict[str, str],
) -> tuple[str, str]:
    """Resolve a ``.cut`` suite to ``(program_path, program_name)``."""
    resolved_repo = repo.resolve()
    if declared:
        for base in ((repo / cut_rel).parent, repo):
            cand = (base / declared).resolve()
            if cand.is_relative_to(resolved_repo):
                rel = cand.relative_to(resolved_repo).as_posix()
                if rel in prog_paths:
                    return rel, names.get(rel, PurePosixPath(rel).stem.upper())
        key = PurePosixPath(declared).stem.upper()
        if key in by_name:
            picked = _nearest_candidate(cut_rel, by_name[key])
            return picked, names.get(picked, key)
    stem_key = PurePosixPath(cut_rel).name.split(".")[0].upper()
    if stem_key in by_name:
        picked = _nearest_candidate(cut_rel, by_name[stem_key])
        return picked, names.get(picked, stem_key)
    return "", stem_key


def _matches_program_filter(
    filt: str, suite_program: str, suite_program_name: str
) -> bool:
    if not filt:
        return True
    if suite_program and suite_program == filt:
        return True
    return PurePosixPath(filt).stem.upper() == suite_program_name.upper()


def suites(repo: Path, graph: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Discover ``.cut`` test suites under *repo*, optionally filtered by program."""
    raw_filter = str(body.get("program") or "").strip()
    if raw_filter and not _inside(raw_filter):
        raise MockError(f"{raw_filter} is not a valid program path")
    resolved_repo = repo.resolve()
    prog_paths, by_name, names = _program_index(graph)
    found: list[dict[str, Any]] = []
    for cut_path in scan_api.find_suites(repo):
        try:
            resolved_cut = cut_path.resolve(strict=True)
        except OSError:
            continue
        if not resolved_cut.is_relative_to(resolved_repo) or not resolved_cut.is_file():
            continue
        cut_rel = resolved_cut.relative_to(resolved_repo).as_posix()
        try:
            text = resolved_cut.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        suite_name, declared, test_cases, boundaries = _parse_cut_metadata(
            text, resolved_cut.stem
        )
        program, program_name = _resolve_suite_program(
            repo, cut_rel, declared, prog_paths, by_name, names
        )
        if not _matches_program_filter(raw_filter, program, program_name):
            continue
        found.append(
            {
                "cutFile": cut_rel,
                "program": program,
                "programName": program_name,
                "suiteName": suite_name,
                "testCases": test_cases,
                "boundaries": boundaries,
            }
        )
    ready, note = _toolchain_status()
    return {
        "suites": found,
        "toolchainReady": ready,
        "toolchainNote": note,
    }


def _checked_cut_file(repo: Path, body: dict[str, Any]) -> tuple[str, Path]:
    raw_cut = str(body.get("cutFile") or "").strip()
    if not raw_cut or not _inside(raw_cut) or not raw_cut.lower().endswith(".cut"):
        raise MockError(f"{raw_cut or 'cutFile'} is not a valid .cut suite path")
    resolved_repo = repo.resolve()
    candidate = (resolved_repo / raw_cut).resolve()
    if not candidate.is_relative_to(resolved_repo) or not candidate.is_file():
        raise MockError(f"{raw_cut} does not exist inside this repository")
    return candidate.relative_to(resolved_repo).as_posix(), candidate


def _normalize_assertions(raw_case: dict[str, Any]) -> list[dict[str, Any]]:
    raw_assertions = raw_case.get("assertions")
    if isinstance(raw_assertions, list):
        return [
            {
                "label": str(a.get("label") or a.get("message") or ""),
                "expected": "" if a.get("expected") is None else str(a.get("expected")),
                "actual": "" if a.get("actual") is None else str(a.get("actual")),
                "passed": bool(a.get("passed", False)),
            }
            for a in raw_assertions
            if isinstance(a, dict)
        ]
    return [
        {
            "label": str(f.get("message") or f.get("kind") or "assertion"),
            "expected": "" if f.get("expected") is None else str(f.get("expected")),
            "actual": "" if f.get("actual") is None else str(f.get("actual")),
            "passed": False,
        }
        for f in saved.as_list(raw_case.get("failures"))
        if isinstance(f, dict)
    ]


def _normalize_case(raw_case: dict[str, Any]) -> dict[str, Any]:
    raw_status = str(raw_case.get("status") or "").strip().lower()
    if raw_status == "passed":
        status = "passed"
    elif raw_status == "failed":
        status = "failed"
    else:
        status = "error"
    raw_dur = raw_case.get("durationMs")
    duration_ms = (
        float(raw_dur)
        if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool)
        else None
    )
    assertions = _normalize_assertions(raw_case)
    error = str(raw_case.get("error") or raw_case.get("crashDetail") or "")
    if not error and status == "error":
        msgs = [a["label"] for a in assertions if a["label"]]
        error = "; ".join(msgs)
    return {
        "name": str(raw_case.get("name") or "unnamed"),
        "status": status,
        "durationMs": duration_ms,
        "assertions": assertions,
        "error": error,
    }


def _extract_run_cases(document: dict[str, Any]) -> list[dict[str, Any]]:
    raw_cases: list[dict[str, Any]] = []
    for report in saved.as_list(document.get("reports")):
        if isinstance(report, dict):
            raw_cases.extend(
                c for c in saved.as_list(report.get("cases")) if isinstance(c, dict)
            )
    if not raw_cases:
        raw_cases = [
            c for c in saved.as_list(document.get("cases")) if isinstance(c, dict)
        ]
    return [_normalize_case(c) for c in raw_cases]


def _extract_run_error(code: int, document: dict[str, Any], failed: int) -> str:
    parts: list[str] = []
    if document.get("error"):
        parts.append(str(document["error"]))
    for problem in saved.as_list(document.get("problems")):
        if isinstance(problem, dict) and problem.get("message"):
            msg = str(problem["message"])
            detail = [str(d) for d in saved.as_list(problem.get("detail")) if str(d)]
            parts.append(f"{msg}: {' '.join(detail)}" if detail else msg)
    if parts:
        return "; ".join(parts)
    if (code != 0 or not bool(document.get("ok", True))) and failed == 0:
        return f"lu mock run exited with code {code}"
    return ""


def run(repo: Path, graph: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Execute one ``.cut`` suite via ``lu mock run --json`` and normalize results."""
    cut_rel, cut_path = _checked_cut_file(repo, body)
    if body.get("program"):
        program = _checked_program(graph, body)
    else:
        prog_paths, by_name, names = _program_index(graph)
        text = cut_path.read_text(encoding="utf-8", errors="replace")
        _, declared, _, _ = _parse_cut_metadata(text, cut_path.stem)
        program, _ = _resolve_suite_program(
            repo, cut_rel, declared, prog_paths, by_name, names
        )
    dirs = copybook_dirs(graph, program) if program else []
    argv = (
        ["mock", "run", program, "--cut", cut_rel, *_extra(dirs)]
        if program
        else ["mock", "run", "--cut", cut_rel]
    )
    code, document = _run(repo, [*argv, "--json"], RUN_TIMEOUT)
    cases = _extract_run_cases(document)
    total = len(cases)
    passed = sum(1 for c in cases if c["status"] == "passed")
    failed = total - passed
    error = _extract_run_error(code, document, failed)
    messages = [str(m) for m in saved.as_list(document.get("messages"))]
    output = "\n".join(messages) if messages else str(document.get("output") or "")
    ok = code == 0 and bool(document.get("ok", True)) and failed == 0 and not error
    return {
        "ok": ok,
        "passed": passed,
        "failed": failed,
        "total": total,
        "command": shown(argv),
        "cutFile": cut_rel,
        "program": program,
        "cases": cases,
        "output": output,
        "error": error,
    }
