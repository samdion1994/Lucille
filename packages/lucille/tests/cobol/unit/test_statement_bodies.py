"""The canonical nested-statement-body API on the statement models.

``src/lucille/cobol/models/statements/base.py`` owns the one list of attributes
that hold a nested statement body (IF arms, inline PERFORM, every handler
clause, EVALUATE / SEARCH WHEN arms). Analyzers walk nested statements
through ``iter_clause_bodies()`` / ``walk_statements()`` instead of keeping
private attribute lists, which drifted (audit 2026-09-27 §3.5).

The guard tests here fail when a statement node class gains a statement-list
attribute the canonical list does not name -- statically (from the
annotations in each class's source) and dynamically (from every statement
the sample corpus parses into).
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
import textwrap
from pathlib import Path
from typing import Any

import pytest

import lucille.cobol
from lucille.cobol import parse_cobol
from lucille.cobol.models.ast_base import SourceLocation
from lucille.cobol.models.statements import (
    HANDLER_CLAUSE_ATTRS,
    HANDLER_CLAUSE_PAIRS,
    HANDLER_CLAUSE_PHRASES,
    NESTED_BODY_ATTRS,
    STATEMENT_LIST_ATTRS,
    WHEN_ARM_ATTRS,
    ClauseAttr,
    CobolStatement,
    SearchStatement,
    WhenClause,
    iter_clause_bodies,
    walk_statements,
)
from tests.cobol._builders import FAIL_FAST, parse

SAMPLES = Path(__file__).resolve().parents[1] / "samples"

#: An annotation naming a statement list or a WHEN arm.
_BODY_ANNOTATION_RE = re.compile(
    r"list\[[^\]]*\b(?:CobolStatement|\w+Statement|WhenClause)\b|\bWhenClause\b"
)


def _import_all_modules() -> None:
    for module in pkgutil.walk_packages(lucille.cobol.__path__, "lucille.cobol."):
        if module.name.startswith(
            ("lucille.workspace.agent", "lucille.cobol.jcl", "lucille.cobol.cli")
        ) or module.name.endswith("__main__"):
            continue  # extras and entry points; no statement node classes there
        try:
            importlib.import_module(module.name)
        except ImportError:
            continue


def _all_statement_classes() -> list[type]:
    _import_all_modules()
    found: list[type] = []
    pending = [CobolStatement]
    while pending:
        cls = pending.pop()
        for sub in cls.__subclasses__():
            if sub not in found and sub.__module__.startswith("lucille.cobol."):
                found.append(sub)
                pending.append(sub)
    return found


def _annotated_body_attrs(cls: type) -> set[str]:
    try:
        source = inspect.getsource(cls)
    except (OSError, TypeError):
        return set()
    return _body_attrs_in_source(source)


def _body_attrs_in_source(source: str) -> set[str]:
    """``self.<name>: <annotation>`` assignments in *source* whose annotation
    is a statement list or a WHEN arm."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(textwrap.dedent(source))):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Attribute)
            and isinstance(node.target.value, ast.Name)
            and node.target.value.id == "self"
            and _BODY_ANNOTATION_RE.search(ast.unparse(node.annotation))
        ):
            names.add(node.target.attr)
    return names


def _uncovered(classes: list[type]) -> dict[str, set[str]]:
    missing: dict[str, set[str]] = {}
    for cls in classes:
        extra = _annotated_body_attrs(cls) - set(NESTED_BODY_ATTRS)
        if extra:
            missing[f"{cls.__module__}.{cls.__qualname__}"] = extra
    return missing


class TestCanonicalListCoversEveryStatementClass:
    def test_static_annotations_are_covered(self) -> None:
        classes = _all_statement_classes()
        assert len(classes) > 50  # the scan really found the node classes
        assert _uncovered(classes) == {}, (
            "statement node attributes hold a nested statement body but are "
            "missing from NESTED_BODY_ATTRS in models/statements/base.py"
        )

    def test_guard_flags_a_new_clause_body(self) -> None:
        """The static scan does catch an attribute the list does not name."""
        source = """
            class NewVerbStatement(CobolStatement):
                def __init__(self, location):
                    super().__init__("NEWVERB", location)
                    self.on_new_condition: list[CobolStatement] | None = None
                    self.arms: list[WhenClause] = []
                    self.at_end_clause: list[CobolStatement] | None = None
                    self.names: list[str] = []
        """
        found = _body_attrs_in_source(source)
        assert found == {"on_new_condition", "arms", "at_end_clause"}
        assert found - set(NESTED_BODY_ATTRS) == {"on_new_condition", "arms"}

    def test_every_handler_attribute_is_declared_on_a_node(self) -> None:
        """No stale entry: every canonical attribute exists on some node."""
        declared: set[str] = set()
        for cls in _all_statement_classes():
            declared |= _annotated_body_attrs(cls)
        # SEARCH's WHEN arms are dicts (annotated list[dict[...]]).
        assert set(NESTED_BODY_ATTRS) - declared <= {"when_clauses"}

    @pytest.mark.parametrize(
        "path", sorted(SAMPLES.glob("*.cbl")), ids=lambda p: p.name
    )
    def test_parsed_statements_hold_bodies_only_in_listed_attrs(
        self, path: Path
    ) -> None:
        result = parse_cobol(path.read_text(encoding="utf-8", errors="replace"))
        if result.ast is None:
            pytest.skip("sample does not parse")
        for unit in result.ast.program_units():
            for stmt in unit.get_all_statements():
                for name, value in vars(stmt).items():
                    if name in ("children", "parent") or name.startswith("_"):
                        continue
                    items = value if isinstance(value, list) else [value]
                    holds_statements = any(
                        isinstance(item, CobolStatement) for item in items
                    )
                    holds_arms = any(
                        isinstance(item, WhenClause)
                        or (isinstance(item, dict) and "statements" in item)
                        for item in items
                    )
                    if holds_statements:
                        assert name in STATEMENT_LIST_ATTRS, (type(stmt), name)
                    if holds_arms:
                        assert name in WHEN_ARM_ATTRS, (type(stmt), name)


class TestCanonicalLists:
    def test_handler_lists_agree(self) -> None:
        flat = [attr for pair in HANDLER_CLAUSE_PAIRS for attr in pair]
        assert tuple(flat) == HANDLER_CLAUSE_ATTRS
        assert set(HANDLER_CLAUSE_PHRASES) == set(HANDLER_CLAUSE_ATTRS)
        assert len(set(NESTED_BODY_ATTRS)) == len(NESTED_BODY_ATTRS)

    def test_receive_and_eop_bodies_are_listed(self) -> None:
        # The bodies several private copies used to miss.
        for attr in ("not_at_eop_clause", "no_data_clause", "with_data_clause"):
            assert attr in HANDLER_CLAUSE_ATTRS


_PROGRAM = """\
       IDENTIFICATION DIVISION.
       PROGRAM-ID. BODIES.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-MSG PIC X(10).
       01 WS-X PIC 9.
       01 WS-T.
          05 WS-E PIC X OCCURS 3 INDEXED BY WS-I.
       COMMUNICATION SECTION.
       CD IN-Q FOR INPUT.
          05 IN-STATUS PIC XX.
       PROCEDURE DIVISION.
       MAIN-PARA.
           IF WS-X = 1 DISPLAY 'THEN' ELSE DISPLAY 'ELSE' END-IF
           EVALUATE WS-X
               WHEN 1 DISPLAY 'W1'
               WHEN OTHER DISPLAY 'OTHER'
           END-EVALUATE
           SEARCH WS-E
               AT END DISPLAY 'AT-END'
               WHEN WS-E (WS-I) = 'X' DISPLAY 'S-WHEN'
           END-SEARCH
           PERFORM 2 TIMES DISPLAY 'LOOP' END-PERFORM
           ADD 1 TO WS-X ON SIZE ERROR DISPLAY 'SIZE' END-ADD
           RECEIVE IN-Q MESSAGE INTO WS-MSG
               NO DATA DISPLAY 'NO-DATA'
           END-RECEIVE
           STOP RUN.
"""


def _statements() -> list[Any]:
    result = parse(_PROGRAM, recovery=FAIL_FAST)
    assert result.success, result.errors
    return list(result.ast.procedure_division.paragraphs[0].statements)


def _displayed(statements: Any) -> list[str]:
    return [
        s.operands[0].strip("'\"")
        for s in statements
        if s.statement_type == "DISPLAY" and s.operands
    ]


class TestIterClauseBodies:
    def test_shapes_and_kinds(self) -> None:
        if_stmt, evaluate, search, perform, add, receive, _ = _statements()
        assert [(b.attr, b.kind) for b in if_stmt.iter_clause_bodies()] == [
            ("then_statements", "branch"),
            ("else_statements", "branch"),
        ]
        bodies = list(evaluate.iter_clause_bodies())
        assert [(b.attr, b.position) for b in bodies] == [
            ("when_clauses", 1),
            ("default_when", None),
        ]
        assert bodies[0].clause is evaluate.when_clauses[0]
        assert bodies[1].clause is evaluate.default_when
        # SEARCH: AT END (written first) before the WHEN arms.
        assert [(b.attr, b.kind) for b in search.iter_clause_bodies()] == [
            ("at_end_clause", "handler"),
            ("when_clauses", "branch"),
        ]
        assert [b.kind for b in perform.iter_clause_bodies()] == ["loop"]
        assert [b.attr for b in add.iter_clause_bodies()] == ["on_size_error"]
        assert [b.attr for b in receive.iter_clause_bodies()] == ["no_data_clause"]

    def test_filters(self) -> None:
        _, _, search, perform, add, _, _ = _statements()
        assert [b.attr for b in search.iter_clause_bodies(include_handlers=False)] == [
            "when_clauses"
        ]
        assert list(perform.iter_clause_bodies(include_loops=False)) == []
        assert list(add.iter_clause_bodies(include_handlers=False)) == []

    def test_include_empty(self) -> None:
        if_stmt = parse(
            _PROGRAM.replace(" ELSE DISPLAY 'ELSE'", ""), recovery=FAIL_FAST
        ).ast
        first = if_stmt.procedure_division.paragraphs[0].statements[0]
        assert [b.attr for b in first.iter_clause_bodies()] == ["then_statements"]
        assert [b.attr for b in first.iter_clause_bodies(include_empty=True)] == [
            "then_statements",
            "else_statements",
        ]

    def test_iter_child_statements_and_plain_objects(self) -> None:
        if_stmt = _statements()[0]
        assert _displayed(if_stmt.iter_child_statements()) == ["THEN", "ELSE"]
        assert list(iter_clause_bodies(object())) == []


class TestWalkStatements:
    def test_every_body_in_source_order(self) -> None:
        assert _displayed(walk_statements(_statements())) == [
            "THEN",
            "ELSE",
            "W1",
            "OTHER",
            "AT-END",
            "S-WHEN",
            "LOOP",
            "SIZE",
            "NO-DATA",
        ]

    def test_without_handlers(self) -> None:
        assert _displayed(walk_statements(_statements(), include_handlers=False)) == [
            "THEN",
            "ELSE",
            "W1",
            "OTHER",
            "S-WHEN",
            "LOOP",
        ]

    def test_shared_node_yielded_once_and_deep_nesting(self) -> None:
        depth = 150
        nested = "\n".join(
            [f"           IF WS-X = {i % 9} " for i in range(depth)]
            + ["               DISPLAY 'DEEP'"]
            + ["           END-IF" for _ in range(depth)]
        )
        source = _PROGRAM.split("       MAIN-PARA.\n")[0] + (
            f"       MAIN-PARA.\n{nested}\n           STOP RUN.\n"
        )
        result = parse(source, recovery=FAIL_FAST)
        statements = result.ast.procedure_division.paragraphs[0].statements
        walked = list(walk_statements(statements + statements))
        assert len(walked) == len({id(s) for s in walked})
        assert _displayed(walked) == ["DEEP"]


# ---------------------------------------------------------------------------
# Every statement class, every body attribute: reached by the one walker
# ---------------------------------------------------------------------------

_SRC = Path(lucille.cobol.__file__).resolve().parents[1]

#: Where the clause attribute names may be spelled out: the models that
#: declare them and the parsers that fill them.
_NAME_OWNERS = (
    _SRC / "cobol" / "models",
    _SRC / "cobol" / "parsers",
)


def _instantiate(cls: type) -> Any:
    """*cls* built from its required arguments only: a SourceLocation for
    ``location`` and a placeholder string for everything else."""
    kwargs: dict[str, Any] = {}
    parameters = list(inspect.signature(cls.__init__).parameters.items())
    for name, parameter in parameters[1:]:
        if parameter.default is not inspect.Parameter.empty or parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        kwargs[name] = SourceLocation(1, 1) if name == "location" else "X"
    return cls(**kwargs)


def _body_attrs_of(cls: type, instance: Any) -> set[str]:
    """Every attribute of *instance* that holds a nested statement body:
    annotated as one anywhere in *cls*'s hierarchy, or a canonical name the
    instance carries."""
    attrs: set[str] = set()
    for klass in cls.__mro__:
        if issubclass(klass, CobolStatement):
            attrs |= _annotated_body_attrs(klass)
    return attrs | {a for a in NESTED_BODY_ATTRS if hasattr(instance, a)}


def _probe() -> CobolStatement:
    return CobolStatement("PROBE", SourceLocation(1, 1))


class TestEveryStatementClassIsWalked:
    def test_every_body_attribute_is_reached_by_iter_clause_bodies(self) -> None:
        """Fill each body attribute of each statement class with a probe
        statement, in the shape that attribute holds, and require
        ``iter_clause_bodies`` (hence ``walk_statements``) to reach it."""
        classes = _all_statement_classes()
        assert len(classes) > 50
        missed: dict[str, set[str]] = {}
        checked = 0
        for cls in classes:
            instance = _instantiate(cls)
            probes: dict[str, CobolStatement] = {}
            for attr in sorted(_body_attrs_of(cls, instance)):
                probe = _probe()
                probes[attr] = probe
                if attr == ClauseAttr.WHEN_CLAUSES:
                    if isinstance(instance, SearchStatement):
                        arm: Any = {"condition": "X", "statements": [probe]}
                    else:
                        arm = WhenClause([], SourceLocation(1, 1))
                        arm.statements = [probe]
                    setattr(instance, attr, [arm])
                elif attr == ClauseAttr.DEFAULT_WHEN:
                    other = WhenClause([], SourceLocation(1, 1))
                    other.statements = [probe]
                    setattr(instance, attr, other)
                else:
                    setattr(instance, attr, [probe])
            reached = {
                id(statement)
                for body in iter_clause_bodies(instance)
                for statement in body.statements
            }
            walked = {id(s) for s in walk_statements([instance])}
            lost = {a for a, p in probes.items() if id(p) not in reached & walked}
            if lost:
                missed[cls.__qualname__] = lost
            checked += len(probes)
        assert checked > 40  # the probes really went in
        assert missed == {}, (
            "iter_clause_bodies does not reach these statement bodies; name "
            "the attribute in models/statements/base.py"
        )

    def test_clause_attr_names_every_body_attribute(self) -> None:
        names = {
            value
            for key, value in vars(ClauseAttr).items()
            if key.isupper() and isinstance(value, str)
        }
        assert names == set(NESTED_BODY_ATTRS)
        assert len(names) == len(NESTED_BODY_ATTRS)


class TestNoPrivateClauseAttributeNames:
    def test_only_models_and_parsers_spell_clause_attribute_names(self) -> None:
        """Outside the models and parsers, a clause body attribute is named
        through ``ClauseAttr`` or the canonical lists, never a string
        literal: a private list is how ten walkers drifted apart."""
        literal = re.compile(
            "[\"'](?:" + "|".join(map(re.escape, NESTED_BODY_ATTRS)) + ")[\"']"
        )
        offenders: list[str] = []
        for path in sorted(_SRC.rglob("*.py")):
            if any(path.is_relative_to(owner) for owner in _NAME_OWNERS):
                continue
            text = path.read_text(encoding="utf-8")
            for number, line in enumerate(text.splitlines(), start=1):
                if literal.search(line):
                    offenders.append(f"{path.relative_to(_SRC)}:{number}: {line}")
        assert offenders == []
