"""OKF staleness map for lucille.jcl: source prefix -> the .okf pages that cover it."""

from __future__ import annotations

# First matching prefix wins, so specific paths come before their directory.
# A change is covered when ANY of the matched pages changes with it.
MATCH = "first"
OKF_LOG = None  # log.md is an archive: it never stands in for a page

_PIPELINE = ".okf/jcl/core/parsing-pipeline.md"
_PROCS = ".okf/jcl/advanced/proc-expansion.md"
_VALIDATION = ".okf/jcl/advanced/validation.md"

OKF_MAP: list[tuple[str, list[str]]] = [
    ("src/lucille/jcl/model.py", [".okf/jcl/core/data-model.md"]),
    ("src/lucille/jcl/explosion.py", [_PROCS]),
    ("src/lucille/jcl/proc_loader.py", [_PROCS]),
    ("src/lucille/jcl/include_loader.py", [_PROCS]),
    ("src/lucille/jcl/builtin_procs.py", [_PROCS]),
    ("src/lucille/jcl/validators.py", [_VALIDATION]),
    ("src/lucille/jcl/parameter_validators.py", [_VALIDATION]),
    ("src/lucille/jcl/lint/", [_VALIDATION]),
    ("src/lucille/jcl/cli.py", [".okf/jcl/api/cli-reference.md"]),
    ("src/lucille/jcl/checks.py", [".okf/jcl/api/cli-reference.md"]),
    ("src/lucille/jcl/entry.py", [".okf/jcl/api/cli-reference.md"]),
    ("src/lucille/jcl/deps.py", [".okf/jcl/api/cli-reference.md"]),
    ("src/lucille/jcl/lineage.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/backward_refs.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/serialization.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/__init__.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/api.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/errors.py", [".okf/jcl/api/public-api.md"]),
    ("src/lucille/jcl/", [_PIPELINE, ".okf/jcl/development/workflow.md"]),
    ("tests/jcl/", [".okf/jcl/development/workflow.md"]),
]
