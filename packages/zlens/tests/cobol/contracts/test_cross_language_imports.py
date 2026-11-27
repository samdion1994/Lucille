"""zlens.cobol reads the other languages only where a COBOL feature needs
their input (R11, ``design/workspace/2026-11-24-workspace-layer.md``,
"What stays in cobol"). Work that composes the languages over a checkout
belongs in ``zlens.workspace``; a new ``zlens.jcl`` / ``zlens.defs`` /
``zlens.pl1`` / ``zlens.asm`` import in ``zlens.cobol`` outside the modules
below fails here. Delete an entry when its imports go (a stale one fails).

What is scanned: absolute and relative imports (resolved against the
module's package) and string constants that name a module path
(``"zlens.jcl.api"``, ``"zlens.jcl.api:name"``, the form importlib and the
lazy-export tables take). Not scanned: a name built at run time
(``"zlens." + lang``) or reached as an attribute of ``zlens``. Modules that
read JCL through cobol's own adapter (``zlens.cobol.jcl``, e.g.
``analysis/unused_code.py``) are COBOL readers of that adapter, not of
``zlens.jcl``, and are not listed."""

from __future__ import annotations

import ast
import re
from pathlib import Path

COBOL = Path(__file__).resolve().parents[3] / "src" / "zlens" / "cobol"
OTHER_LANGUAGES = ("jcl", "defs", "pl1", "asm")
#: A module path as a by-name target names it, optionally with ``:attr``.
_TARGET = re.compile(r"[A-Za-z_][\w.]*(:\w+)?")

#: Module (path below ``src/zlens/cobol``) -> why it reads another language.
ALLOWED: dict[str, str] = {
    "jcl/models.py": "the COBOL view of a deck: steps, DDs and the programs "
    "they run, read through zlens.jcl (also mock.jobstream's parse_jcl)",
    "jcl/parser.py": "the same adapter's parser over zlens.jcl",
    "analysis/lineage_jcl.py": "DD bindings across job steps for "
    "analyze lineage / field-impact --jcl",
    "analysis/reference_check.py": "check edits: the JCL references an edit "
    "broke (zlens.jcl.api.get_profile)",
    "analysis/dclgen_check.py": "DCLGEN copybooks against the DB2 DDL (zlens.defs)",
    "analysis/ims_psb_check.py": "DL/I calls against the PSB (zlens.defs)",
    "cli/commands/definition_members.py": "the --ddl / --psb loaders of "
    "check dclgen and analyze ims-dli (zlens.defs)",
}


def _language(module: str) -> str | None:
    parts = module.split(".")
    if len(parts) >= 2 and parts[0] == "zlens" and parts[1] in OTHER_LANGUAGES:
        return parts[1]
    return None


def _absolute(node: ast.ImportFrom, package: str) -> str:
    """The module a relative ``from`` import names, from *package*."""
    parts = package.split(".")
    base = parts[: len(parts) - node.level + 1]
    return ".".join([*base, node.module] if node.module else base)


def _languages_read(tree: ast.AST, package: str = "zlens.cobol") -> set[str]:
    """Other languages *tree* reads; *package* is the module's own package."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(filter(None, (_language(a.name) for a in node.names)))
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node, package) if node.level else node.module or ""
            if module == "zlens":
                found.update(a.name for a in node.names if a.name in OTHER_LANGUAGES)
            elif lang := _language(module):
                found.add(lang)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # A by-name target ("zlens.jcl.api" or "zlens.jcl.api:name") for
            # importlib or a lazy-export table.
            if _TARGET.fullmatch(node.value) and (
                lang := _language(node.value.split(":", 1)[0])
            ):
                found.add(lang)
    return found


def _readers() -> dict[str, set[str]]:
    readers: dict[str, set[str]] = {}
    for path in sorted(COBOL.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(COBOL)
        package = ".".join(["zlens", "cobol", *rel.parent.parts])
        if langs := _languages_read(tree, package):
            readers[path.relative_to(COBOL).as_posix()] = langs
    return readers


def test_only_the_listed_modules_read_another_language() -> None:
    unlisted = {m: sorted(langs) for m, langs in _readers().items() if m not in ALLOWED}
    assert not unlisted, (
        f"zlens.cobol modules reading another language: {unlisted}. A COBOL "
        "feature that needs that input goes in ALLOWED with its reason; work "
        "across languages goes in zlens.workspace"
    )


def test_every_allowance_is_still_used() -> None:
    stale = sorted(set(ALLOWED) - set(_readers()))
    assert not stale, f"drop these allowances: {stale}"


def test_the_scan_sees_each_import_form() -> None:
    source = (
        "import zlens.jcl.api\n"
        "from zlens.defs.api import x\n"
        "from zlens import pl1\n"
        "lazy = {'n': 'zlens.asm.api:name'}\n"
        "from zlens.core import y\n"
        "from . import jcl\n"
        "text = 'zlens.jcl)'\n"
        "message = 'zlens.defs.api could not read the DDL'\n"
    )
    assert _languages_read(ast.parse(source)) == {"jcl", "defs", "pl1", "asm"}


def test_a_relative_import_is_resolved() -> None:
    package = "zlens.cobol.analysis"
    climbs = ast.parse("from ...defs.api import parse_ddl\nfrom ... import asm\n")
    assert _languages_read(climbs, package) == {"defs", "asm"}
    stays = ast.parse("from ..jcl import JclParser\nfrom . import lint\n")
    assert _languages_read(stays, package) == set()
