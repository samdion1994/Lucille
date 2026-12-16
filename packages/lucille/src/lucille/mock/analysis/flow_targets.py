"""Upper-case the PERFORM / GO TO targets of a parsed program.

COBOL names are case-insensitive. lu cobol upper-cases paragraph and
section names (`CobolParagraph.paragraph_name`, the PROCEDURE DIVISION's
`_sections` keys) but keeps a PERFORM or GO TO target as written, so in a
lowercase program `perform read-one` names `read-one` while the paragraph
is `READ-ONE`. Every name lookup in lucille mock's analysis (reachability,
terminator chains, flow mocks, loops) compares the two directly, which
refused every such program. Normalizing the targets once, right after
parsing, keeps all of those lookups exact.

It also names an unnamed main line (#385): statements straight after the
PROCEDURE DIVISION header sit in a paragraph lu cobol names `""`. The
splicer gives that code the header `UT-ORIGINAL-ENTRY` in the compiled
source, so the parsed program carries the same name and a test case can
`PERFORM UT-ORIGINAL-ENTRY` like any other paragraph.
"""

from __future__ import annotations

from typing import Any

_FLOW_STATEMENT_TYPES = ("PerformStatement", "GoStatement")

#: The paragraph header the splicer gives a PROCEDURE DIVISION main line
#: that has no paragraph name of its own, and the name a test case uses
#: to PERFORM it.
ORIGINAL_ENTRY_PARAGRAPH = "UT-ORIGINAL-ENTRY"


def name_unnamed_main_line(program: Any) -> bool:
    """Give the unnamed main line of *program* (a leading paragraph named
    `""` directly under the PROCEDURE DIVISION, outside any SECTION) the
    name `ORIGINAL_ENTRY_PARAGRAPH`, in place. True when it did. Left
    alone when the program already has a paragraph of that name."""
    if program is None:
        return False
    division = program.get_division("PROCEDURE")
    if division is None or not division.children:
        return False
    first = next(
        (
            c
            for c in division.children
            if type(c).__name__ in ("CobolParagraph", "CobolSection")
        ),
        None,
    )
    if first is None or type(first).__name__ != "CobolParagraph":
        return False
    if (first.paragraph_name or "").strip("."):
        return False
    # Only ENTRY statements (an IMS `ENTRY 'DLITCBL' USING ...` before the
    # first paragraph): nothing to run, so the scaffolder keeps falling
    # back to the first named paragraph (#150).
    if not any(type(c).__name__ != "EntryStatement" for c in first.children):
        return False
    for paragraph in program.find_all_by_type("CobolParagraph"):
        if (paragraph.paragraph_name or "").upper() == ORIGINAL_ENTRY_PARAGRAPH:
            return False
    first.paragraph_name = ORIGINAL_ENTRY_PARAGRAPH
    return True


def detach_contained_programs(program: Any) -> None:
    """Take the units nested in (or stacked after) *program* out of its
    child list, in place: lu mock tests the outermost unit, and every
    `find_all_by_type` walk over it must not see a contained unit's
    paragraphs, data items or boundaries (2026-11-03). They stay in
    `contained_programs`, and their source is compiled with the program;
    a CALL to one is a boundary like any other, so it is mocked and the
    contained code never runs under a test."""
    for unit in list(getattr(program, "contained_programs", None) or []):
        if unit in program.children:
            program.remove_child(unit)


def normalize_flow_targets(program: Any) -> None:
    """Upper-case, in place, every PERFORM/GO TO target name of *program*
    (`target_paragraph`, `thru_paragraph`, `target_paragraphs`)."""
    if program is None:
        return
    detach_contained_programs(program)
    name_unnamed_main_line(program)
    for type_name in _FLOW_STATEMENT_TYPES:
        for statement in program.find_all_by_type(type_name):
            for attr in ("target_paragraph", "thru_paragraph"):
                value = getattr(statement, attr, None)
                if isinstance(value, str):
                    setattr(statement, attr, value.upper())
            targets = getattr(statement, "target_paragraphs", None)
            if targets:
                statement.target_paragraphs = [
                    t.upper() if isinstance(t, str) else t for t in targets
                ]
    qualify_shared_paragraphs(program)
    # An ALTERed paragraph's GO TO can go to every ALTER target too.
    from lucille.mock.analysis.alter import extend_altered_go_tos

    extend_altered_go_tos(program)


#: Statements naming a procedure in a plain attribute (no qualifier the
#: parser records): (statement type, attribute names).
_PROCEDURE_ATTRS = (
    ("SortStatement", ("input_procedure", "input_procedure_thru")),
    ("SortStatement", ("output_procedure", "output_procedure_thru")),
    ("MergeStatement", ("output_procedure", "output_procedure_thru")),
    ("XmlJsonStatement", ("processing_procedure", "processing_procedure_thru")),
)


def bare_name(key: str) -> str:
    """The paragraph name of a procedure key: `X` for `X OF S` (the key
    `qualify_shared_paragraphs` gives a paragraph whose name two SECTIONs
    share), the key itself otherwise. What a header line spells."""
    return key.split(" OF ", 1)[0]


def qualify_shared_paragraphs(program: Any) -> dict[str, str]:
    """Name every paragraph whose name two SECTIONs share `<name> OF
    <section>`, in place, and point every PERFORM, GO TO, ALTER, SORT /
    MERGE procedure and XML PARSE PROCESSING PROCEDURE reference at the
    definition it means. Returns {qualified key: bare name}.

    COBOL resolves such a name by section (the `OF`/`IN` qualifier when
    written, else the paragraph in the referencing statement's own
    section), and lu cobol's `ProcedureIndex` applies that rule. Every
    analysis in lu mock keys paragraphs by name, so once the names are
    unique the reachability walk, boundary-site matching, flow mocks and
    splice plans all tell the two bodies apart without knowing about
    sections (issue #284). `X OF S` is also how COBOL itself spells the
    reference: the driver's `PERFORM X OF S` compiles, and a test case
    names the paragraph the same way. A reference the rule leaves
    ambiguous (the compiler rejects it) keeps its bare name, which then
    names no paragraph, so the walk refuses it (UNRESOLVED_FLOW_TARGET).
    Two definitions in ONE section cannot be told apart this way and stay
    as they are (`duplicated_paragraph_names`)."""
    from lucille.cobol.api import ProcedureIndex

    procedure = program.get_division("PROCEDURE") if program is not None else None
    if procedure is None:
        return {}
    index = ProcedureIndex.build(procedure)
    shared = [entry for entry in index.entries if entry.qualified_name]
    if not shared:
        return {}
    resolver = _SharedNames(index, {entry.name for entry in shared})
    resolver.rewrite_flow_statements(program)
    resolver.rewrite_procedure_clauses(program)
    resolver.rewrite_alters(program)
    renamed: dict[str, str] = {}
    for entry in shared:
        # Only paragraphs are qualified (a section's key is its own name);
        # by type name, so start-up does not import the AST classes.
        if type(entry.node).__name__ == "CobolParagraph":
            setattr(entry.node, "paragraph_name", entry.key)  # noqa: B010
            renamed[entry.key] = entry.name
    return renamed


class _SharedNames:
    """Rewrites references to the shared names to their resolved keys."""

    def __init__(self, index: Any, names: set[str]) -> None:
        self.index = index
        self.names = names

    def resolved(self, name: Any, statement: Any, qualifier: str | None) -> Any:
        """The key `name` resolves to from `statement`, or `name` as it is
        (not a shared name, or ambiguous)."""
        from lucille.cobol.api import enclosing_section

        if not isinstance(name, str) or name.strip().upper() not in self.names:
            return name
        keys = self.index.resolve(name, qualifier, enclosing_section(statement))
        return keys[0] if len(keys) == 1 else name

    def rewrite_flow_statements(self, program: Any) -> None:
        from lucille.cobol.api import statement_qualifier

        for type_name in _FLOW_STATEMENT_TYPES:
            for statement in program.find_all_by_type(type_name):
                statement.target_paragraph = self.resolved(
                    getattr(statement, "target_paragraph", None),
                    statement,
                    statement_qualifier(statement, "target_qualifier"),
                )
                if hasattr(statement, "thru_paragraph"):
                    statement.thru_paragraph = self.resolved(
                        statement.thru_paragraph,
                        statement,
                        statement_qualifier(statement, "thru_qualifier"),
                    )
                targets = getattr(statement, "target_paragraphs", None)
                if targets:
                    qualifier = (
                        statement_qualifier(statement, "target_qualifier")
                        if len(targets) == 1
                        else None
                    )
                    statement.target_paragraphs = [
                        self.resolved(t, statement, qualifier) for t in targets
                    ]

    def rewrite_procedure_clauses(self, program: Any) -> None:
        for type_name, attrs in _PROCEDURE_ATTRS:
            for statement in program.find_all_by_type(type_name):
                for attr in attrs:
                    value = getattr(statement, attr, None)
                    if value is not None:
                        setattr(statement, attr, self.resolved(value, statement, None))

    def rewrite_alters(self, program: Any) -> None:
        for statement in program.find_all_by_type("AlterStatement"):
            for pair in getattr(statement, "alterations", None) or []:
                for end in ("from", "to"):
                    pair[f"{end}_paragraph"] = self.resolved(
                        pair.get(f"{end}_paragraph"),
                        statement,
                        pair.get(f"{end}_qualifier"),
                    )
