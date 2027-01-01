"""One program unit's derived facts, each built at most once.

Several analyzers need the same expensive facts about a program: the
cross-reference (:class:`~.xref.XrefReport`), the control flow graph
(:class:`~.program_flow.ProgramFlowReport`), the procedure index
(:class:`~._procedures.ProcedureIndex`), the value tracker's dynamic CALL
targets, the dead-code report and the unused-variable report. Before :class:`ProgramContext`, each
one rebuilt them, so ``lint`` alone ran the flow analyzer several times and
``gen-fixtures`` built the cross-reference in three places.

A context wraps one :class:`~lucille.cobol.models.program.CobolProgram` and
builds each fact lazily, on first use, then hands the same object to every
later reader. Every analyzer that reads one of these facts accepts either a
bare AST or a context in its ``analyze()``; a bare AST gets a context of its
own for the length of that one call, so existing callers keep working and
nothing is shared across calls unless the caller asks for it by passing the
same context::

    from lucille.cobol import parse_cobol
    from lucille.cobol.analysis import LintAnalyzer, ProgramContext

    ctx = ProgramContext(parse_cobol(source).ast)
    flow = ctx.flow                       # built here, once
    lint = LintAnalyzer().analyze(ctx)    # reuses ctx.flow and ctx.xref

The facts are shared, so a reader must not mutate them. A context also
assumes its AST does not change after the first fact is read: build a new
context after editing the tree.

Contained (nested) programs are separate units: each gets its own context,
which :meth:`ProgramContext.unit` builds once and keeps.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..layout.program import ProgramLayoutIndex
from ..models.program import CobolProgram
from ._procedures import ProcedureIndex
from .dead_code import DeadCodeAnalyzer, DeadCodeReport

if TYPE_CHECKING:
    from .program_flow import ProgramFlowReport
    from .unused_variables import UnusedVariableReport
    from .value_tracker import DynamicCallAnalyzer
    from .xref import XrefReport


class ProgramContext:
    """Lazily built, memoized facts about one program unit.

    Args:
        ast: The program unit.
        flow: An already built control flow graph of *ast*, used instead of
            building one (for callers that kept one from an earlier step).
        xref: An already built cross-reference of *ast*, likewise.
    """

    def __init__(
        self,
        ast: CobolProgram,
        *,
        flow: ProgramFlowReport | None = None,
        xref: XrefReport | None = None,
    ) -> None:
        self.ast = ast
        self._flow = flow
        self._xref = xref
        self._procedures: ProcedureIndex | None = None
        self._procedures_built = False
        self._dynamic_calls: DynamicCallAnalyzer | None = None
        self._dead_code: DeadCodeReport | None = None
        self._unused: dict[
            tuple[bool, frozenset[str] | None], UnusedVariableReport
        ] = {}
        self._layout: ProgramLayoutIndex | None = None
        self._file_layout: ProgramLayoutIndex | None = None
        self._units: dict[int, ProgramContext] = {}

    @classmethod
    def of(
        cls,
        target: CobolProgram | ProgramContext,
        *,
        flow: ProgramFlowReport | None = None,
    ) -> ProgramContext:
        """*target* itself when it is a context, else a new context over it.

        *flow* is the ``flow_report=`` an analyzer was handed for backward
        compatibility: it seeds the context's flow graph unless the context
        already built one.
        """
        if isinstance(target, ProgramContext):
            if flow is not None and target._flow is None:
                target._flow = flow
            return target
        return cls(target, flow=flow)

    @property
    def xref(self) -> XrefReport:
        """The cross-reference of the unit (:class:`~.xref.XrefAnalyzer`)."""
        if self._xref is None:
            from .xref import XrefAnalyzer

            self._xref = XrefAnalyzer().analyze(self.ast)
        return self._xref

    @property
    def flow(self) -> ProgramFlowReport:
        """The control flow graph of the unit
        (:class:`~.program_flow.ProgramFlowAnalyzer`)."""
        if self._flow is None:
            from .program_flow import ProgramFlowAnalyzer

            self._flow = ProgramFlowAnalyzer().analyze(self.ast)
        return self._flow

    @property
    def procedures(self) -> ProcedureIndex | None:
        """Every named procedure of the PROCEDURE DIVISION, or ``None`` when
        the unit has none."""
        if not self._procedures_built:
            division = self.ast.procedure_division
            self._procedures = (
                ProcedureIndex.build(division) if division is not None else None
            )
            self._procedures_built = True
        return self._procedures

    @property
    def dynamic_calls(self) -> DynamicCallAnalyzer:
        """The value tracker run over the unit
        (:class:`~.value_tracker.DynamicCallAnalyzer`): its dynamic CALLs
        carry their possible targets, and it answers what values a variable
        can hold. Running it again over the same unit fills the same
        targets, so one run serves every reader (the recursion check, the
        scan's call rows)."""
        if self._dynamic_calls is None:
            from .value_tracker import DynamicCallAnalyzer

            analyzer = DynamicCallAnalyzer()
            analyzer.analyze(self.ast, context=self)
            self._dynamic_calls = analyzer
        return self._dynamic_calls

    @property
    def layout(self) -> ProgramLayoutIndex:
        """The unit's record layouts and files
        (:class:`~lucille.cobol.layout.program.ProgramLayoutIndex`)."""
        if self._layout is None:
            self._layout = ProgramLayoutIndex.build(self.ast)
        return self._layout

    @property
    def file_layout(self) -> ProgramLayoutIndex:
        """The unit's file-only layout index: ``file_names``,
        ``records_for_file`` and ``file_facts`` without the field-resolution
        pass :attr:`layout` pays. Field lookups find nothing on it
        (``files_only``); readers that only ask file questions use it."""
        if self._file_layout is None:
            self._file_layout = ProgramLayoutIndex.build_file_index(self.ast)
        return self._file_layout

    @property
    def standalone(self) -> bool:
        """Whether the unit neither contains nor is contained in another
        program: the value tracker then touches only its own statements,
        so one run of it serves every reader whatever ran in between."""
        return self.ast.parent is None and not self.ast.contained_programs

    @property
    def dead_code(self) -> DeadCodeReport:
        """The unit's unreferenced procedures
        (:class:`~.dead_code.DeadCodeAnalyzer`)."""
        if self._dead_code is None:
            self._dead_code = DeadCodeAnalyzer().analyze(self.ast)
        return self._dead_code

    def unused_variables(
        self,
        *,
        include_copybook_variables: bool = True,
        copybook_item_names: set[str] | None = None,
    ) -> UnusedVariableReport:
        """The unit's unreferenced data items
        (:class:`~.unused_variables.UnusedVariableAnalyzer`), built once per
        ``(include_copybook_variables, copybook_item_names)`` pair and shared
        by every reader of that provenance view. A reader must not mutate the
        report."""
        # An empty provenance set grades exactly like none (no item is in
        # it), so it shares the default run; only excluding copybook
        # variables makes None and an empty set differ (the caveat).
        if not copybook_item_names:
            names: frozenset[str] | None = (
                None
                if include_copybook_variables or copybook_item_names is None
                else frozenset()
            )
        else:
            names = frozenset(copybook_item_names)
        key = (include_copybook_variables, names)
        report = self._unused.get(key)
        if report is None:
            from .unused_variables import UnusedVariableAnalyzer

            report = UnusedVariableAnalyzer().analyze(
                self.ast,
                include_copybook_variables=include_copybook_variables,
                copybook_item_names=copybook_item_names,
            )
            self._unused[key] = report
        return report

    def unit(self, program: CobolProgram) -> ProgramContext:
        """The context of *program*: this one when it is this context's own
        AST, else a context built once per contained program and kept."""
        if program is self.ast:
            return self
        found = self._units.get(id(program))
        if found is None or found.ast is not program:
            found = ProgramContext(program)
            self._units[id(program)] = found
        return found


__all__ = ["ProgramContext"]
