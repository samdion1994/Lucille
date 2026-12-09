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
import shlex
import subprocess
import threading
from pathlib import Path, PurePosixPath
from typing import Any

from lucille.workspace.floorplan import saved
from lucille.workspace.floorplan.agents import lucille_command, where

#: Seconds a dependency list / a generate may take.
LIST_TIMEOUT = 120
GENERATE_TIMEOUT = 600
SCENARIOS = ("happy", "branches", "all")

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
