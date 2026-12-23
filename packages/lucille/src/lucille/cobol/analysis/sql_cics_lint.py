"""Security and hygiene lint for embedded SQL and CICS.

A COBOL program that talks to DB2 and CICS carries two failure surfaces the
COBOL compiler says nothing about, because neither ``EXEC SQL`` nor ``EXEC
CICS`` is COBOL: the precompiler rewrites the block and moves on.  Whether
the program then looked at what came back is nobody's job to check.  This
module makes it somebody's job.

What it reports, and why each one is a real defect rather than a style note:

``SQL_NO_SQLCODE_CHECK``
    An executable ``EXEC SQL`` statement whose outcome is never looked at:
    nothing in the statements that follow it mentions ``SQLCODE``,
    ``SQLSTATE`` or ``SQLCA``, and no ``WHENEVER SQLERROR`` handler is in
    effect.  DB2 does not raise; it sets a number and returns.  An UPDATE
    that matched no rows, a FETCH that hit -911, an INSERT rejected on a
    duplicate key -- all of them fall straight through to the next statement,
    and the program commits whatever it was going to commit.  This is the
    single most common real defect in DB2 COBOL, and the cheapest to find.

``SQL_DYNAMIC_CONCATENATION``
    A host variable handed to ``PREPARE`` or ``EXECUTE IMMEDIATE`` whose
    content was assembled by ``STRING`` from a data item, or moved in from
    another data item.  That is SQL injection with a mainframe accent: the
    text is a statement, and something that is not a literal decided part of
    it.  Parameter markers (``EXECUTE ... USING :HV``) are the fix and are
    never flagged.

``SQL_HARDCODED_CREDENTIALS``
    A literal user id or password in ``EXEC SQL CONNECT``.  It is in the
    source, in the listing, in the load library, and in every copy anybody
    ever took of any of them.

``SQL_SELECT_WITHOUT_INTO``
    A singleton ``SELECT`` with no ``INTO`` and no cursor.  The precompiler
    accepts it; the row goes nowhere.

``CICS_NO_RESP_HANDLING``
    An ``EXEC CICS`` command with no ``RESP``/``RESP2``, no ``NOHANDLE`` and
    no ``HANDLE CONDITION``/``IGNORE CONDITION`` in effect.  The default action for most CICS
    conditions is to abend the task, so the failure mode is not a wrong
    answer but a dropped transaction, mid-update.

``CICS_ABEND_WITHOUT_HANDLER``
    ``EXEC CICS ABEND`` with no ``HANDLE ABEND`` established.  Reported as
    info: it is frequently deliberate, and worth seeing rather than worth
    fixing.

What it deliberately does *not* do is guess.  Three things in the parsed
form of an EXEC block are lossy, and each one is answered with an entry in
:attr:`SqlCicsReport.unchecked` rather than with a finding:

* A credential operand with neither a colon nor quotes (``USING
  WS-PASSWORD``) is a data item written without its host-variable colon,
  or a mistake; one that matches a declared DATA DIVISION item is reported
  as unchecked, not as a hardcoded password. (EXEC SQL text keeps a
  literal's quotes -- ``USING 'S3CRET'`` -- since 2026-09-28; before that
  the two forms reduced to the same tokens.)
* ``STRING`` operands lose their quotes the same way, so a ``STRING`` whose
  operands name nothing declared cannot be told from a ``STRING`` of pure
  literals.
* A CICS command with a ``HANDLE CONDITION`` (or ``IGNORE CONDITION``) in
  effect that names only specific conditions (``NOTFND``, ``DUPREC``, ...)
  cannot be graded, because nothing in the AST says which conditions *this*
  command can raise.  Only the catch-all ``ERROR`` handler (or ``IGNORE
  CONDITION ERROR``) counts as coverage; anything narrower is reported as
  unchecked.

Two conservatisms are worth stating plainly, since they shape the findings:

* ``WHENEVER`` and the CICS handler commands are tracked in **source
  order**, which is what the precompiler does -- not in execution order.
  That is correct for ``WHENEVER`` by definition and an approximation for
  ``PUSH HANDLE``/``POP HANDLE``.
* The search for a status-code check spans the SQL statement's own paragraph
  and, transitively, every paragraph ``PERFORM``ed from it and the paragraph
  (or section) an unconditional single-target ``GO TO`` written directly in
  it transfers to (#557).  A check that happens only in the paragraph the
  program falls through into, or behind a conditional or ``GO TO ...
  DEPENDING ON`` jump, is not seen, and the statement is reported.
* The text handed to ``PREPARE`` / ``EXECUTE IMMEDIATE`` is traced through
  every ``STRING`` and ``MOVE`` into it anywhere in the program unit, unless
  a ``MOVE`` written directly in the same paragraph, before the statement,
  overwrites the whole item. Then only that MOVE and what can run between it
  and the statement count (``_WriterFlow``), so a buffer reused for a
  constant statement is not blamed on an earlier ``STRING``.

Typical usage::

    from lucille.cobol import parse_cobol
    from lucille.cobol.analysis.sql_cics_lint import SqlCicsAnalyzer

    report = SqlCicsAnalyzer().analyze(parse_cobol(source).ast)
    for violation in report.violations:
        print(violation.severity, violation.kind, violation.message)
    report.unchecked   # what this run could not speak for, and why
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from .._vocabulary import FIGURATIVE_CONSTANTS_WITH_ALL
from ..models.ast_base import ASTNode, SourceLocation
from ..models.program import CobolParagraph, CobolProgram, CobolSection
from ..models.sql_statements import (
    DeclareCursorStatement,
    ExecSQLStatement,
    _strip_sql_literals_and_comments,
)
from ..models.statements import (
    EvaluateStatement,
    GobackStatement,
    GoStatement,
    IfStatement,
    MoveStatement,
    PerformStatement,
    StopStatement,
    StringStatement,
)
from ..models.statements.base import CobolStatement, iter_clause_bodies
from ..parsers.statements.ibm_exec_statements import ExecCicsStatement
from ._names import bare_item_name
from .caveats import input_caveats, merge_caveats

#: Severity ordering, shared with :mod:`.lint` so an EXEC finding grades on
#: the same scale as every other rule.
SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

#: Stable ``kind`` strings. Callers filter on these; the wording of a
#: message may change, these may not.
KIND_NO_SQLCODE_CHECK = "SQL_NO_SQLCODE_CHECK"
KIND_DYNAMIC_CONCATENATION = "SQL_DYNAMIC_CONCATENATION"
KIND_HARDCODED_CREDENTIALS = "SQL_HARDCODED_CREDENTIALS"
KIND_SELECT_WITHOUT_INTO = "SQL_SELECT_WITHOUT_INTO"
KIND_CICS_NO_RESP = "CICS_NO_RESP_HANDLING"
KIND_CICS_ABEND_NO_HANDLER = "CICS_ABEND_WITHOUT_HANDLER"

#: Severity per kind, so a consumer can grade a finding without a lookup
#: table of its own.
SEVERITY_BY_KIND: dict[str, str] = {
    KIND_NO_SQLCODE_CHECK: SEVERITY_WARNING,
    KIND_DYNAMIC_CONCATENATION: SEVERITY_ERROR,
    KIND_HARDCODED_CREDENTIALS: SEVERITY_ERROR,
    KIND_SELECT_WITHOUT_INTO: SEVERITY_WARNING,
    KIND_CICS_NO_RESP: SEVERITY_WARNING,
    KIND_CICS_ABEND_NO_HANDLER: SEVERITY_INFO,
}

#: Naming any of these in a statement counts as having looked at the outcome
#: of the SQL that preceded it. ``SQLCA`` is included because
#: ``CALL 'DB2ERROR' USING SQLCA`` is the house style of a good half of the
#: DB2 shops in existence: the check is real, it just lives in a subprogram.
_SQL_STATUS_WORDS = frozenset({"SQLCODE", "SQLSTATE", "SQLCA"})

#: ``sql_type`` values that are precompiler declarations rather than
#: executable statements. None of them sets SQLCODE at run time, so demanding
#: a status check after one would be a pure false positive.
_NON_EXECUTABLE_SQL_TYPES = frozenset(
    {"DECLARE CURSOR", "DECLARE TABLE", "INCLUDE", "WHENEVER"}
)

#: The same idea for blocks the parser classifies as ``UNKNOWN``: matched
#: against the leading words of the block's own text.
_NON_EXECUTABLE_PREFIXES: tuple[str, ...] = (
    "BEGIN DECLARE SECTION",
    "END DECLARE SECTION",
)

_DECLARE_GLOBAL_TEMPORARY_RE = re.compile(
    r"^DECLARE\s+GLOBAL\s+TEMPORARY\s+TABLE\b", re.IGNORECASE
)

#: ``DECLARE`` is non-executable only in these forms; ``DECLARE GLOBAL
#: TEMPORARY TABLE`` executes and sets SQLCODE like any other statement.
_DECLARE_NON_EXECUTABLE_RE = re.compile(
    r"^DECLARE\s+\S+\s+(?:.*\b)?(?:CURSOR|STATEMENT|VARIABLE)\b|^DECLARE\s+\S+\s+TABLE\b",
    re.IGNORECASE,
)

#: CICS commands that manage the condition handlers rather than request a
#: resource. They set the state this analyzer tracks; grading them against it
#: would be circular.
_CICS_HANDLER_COMMANDS = frozenset({"HANDLE", "IGNORE", "PUSH", "POP"})

#: The "label" recorded for a condition named by ``IGNORE CONDITION``. Not a
#: valid paragraph name, so it cannot collide with a real one.
_IGNORED = "(IGNORED)"

#: CICS commands exempt from :data:`KIND_CICS_NO_RESP`, each with the reason
#: it is exempt. Kept explicit -- an exemption nobody can justify is how a
#: lint rule quietly stops finding anything.
CICS_NO_RESP_EXEMPT: dict[str, str] = {
    "RETURN": (
        "control returns to CICS and never to the next COBOL statement, so a "
        "RESP value could not be inspected even if one were requested"
    ),
    "XCTL": "control transfers to another program and never comes back",
    "ABEND": (
        "terminates the task by design; its own finding is "
        f"{KIND_CICS_ABEND_NO_HANDLER}"
    ),
    "SEND": (
        "terminal/BMS output, whose conditions are configuration faults that "
        "abend the task rather than outcomes a program branches on; flagging "
        "every SEND in a BMS program would bury the findings that matter"
    ),
    "ASKTIME": "no exceptional condition is defined for it",
    "SUSPEND": "no exceptional condition is defined for it",
}

#: CICS commands still reported under :data:`KIND_CICS_NO_RESP`, but as
#: info: the conditions they define are programming or set-up faults a
#: program does not branch on in practice, so a missing RESP there is worth
#: seeing, not worth a warning in every CICS program. Each with the reason.
CICS_NO_RESP_LOW_RISK: dict[str, str] = {
    "ASSIGN": "its only condition, INVREQ, means an option is invalid for the task",
    "FORMATTIME": "its only condition, INVREQ, means the ABSTIME value is invalid",
    "ENDBR": (
        "ending a browse fails only when no browse is active or the file is "
        "gone, which the STARTBR before it would already have reported"
    ),
    "SYNCPOINT": (
        "its one condition, ROLLEDBACK, is raised only when a distributed "
        "partner backs out"
    ),
}

#: Credential-bearing keywords in ``EXEC SQL CONNECT``: what a literal
#: there is, and the host variable that should hold it instead.
_CONNECT_CREDENTIAL_KEYWORDS: dict[str, tuple[str, str]] = {
    "USING": ("password", ":WS-PASSWORD"),
    "PASSWORD": ("password", ":WS-PASSWORD"),
    "USER": ("authorization id", ":WS-USERID"),
}

#: ``KEYWORD operand`` inside a CONNECT. The separator is optional because
#: the EXEC text collector attaches a host variable's colon to the preceding
#: word (``USER:WS-UID``).
_CONNECT_OPERAND_RE = re.compile(
    r"\b(USING|PASSWORD|USER)\b\s*([^\s,]+)",
    re.IGNORECASE,
)

#: ``WHENEVER <condition> <action>``. ``NOT FOUND`` is two words; the rest
#: are one.
_WHENEVER_RE = re.compile(
    r"^\s*WHENEVER\s+(NOT\s+FOUND|SQLERROR|SQLWARNING)\s+(.+)$",
    re.IGNORECASE | re.DOTALL,
)

#: A host-variable ``INTO`` in a singleton SELECT. Tolerant of the missing
#: space the EXEC text collector leaves behind (``INTO:WS-NAME``).
_INTO_HOST_VAR_RE = re.compile(r"\bINTO\s*:", re.IGNORECASE)

#: ``EXECUTE IMMEDIATE`` -- the only ``EXECUTE`` form that takes statement
#: *text*. Plain ``EXECUTE stmt USING :hv`` passes parameter markers and is
#: the safe idiom.
_EXECUTE_IMMEDIATE_RE = re.compile(r"^\s*EXECUTE\s+IMMEDIATE\b", re.IGNORECASE)

#: A COBOL literal as the parser preserves it in a MOVE: quoted text, a
#: number, or a figurative constant.
_FIGURATIVE_CONSTANTS = FIGURATIVE_CONSTANTS_WITH_ALL


# ---------------------------------------------------------------------------
# Public data structures
# ---------------------------------------------------------------------------


@dataclass
class SqlCicsViolation:
    """One embedded-SQL or CICS defect.

    Attributes:
        kind: One of the ``KIND_*`` constants in this module.
        severity: ``error``, ``warning`` or ``info`` -- always
            :data:`SEVERITY_BY_KIND` for *kind*.
        message: One sentence saying what is wrong and what to do about it.
        location: Where the offending statement is.
        symbol: What the finding is *about*: the SQL statement type
            (``SELECT``, ``PREPARE``, ...), the CICS command verb (``READ``,
            ``LINK``, ...), or, for a dynamic-SQL finding, the host variable
            whose content is untrusted.
        detail: Machine-readable specifics -- the traced assignment, the
            option keyword, the active handler -- for a consumer that wants
            more than the sentence.
    """

    kind: str
    severity: str
    message: str
    location: SourceLocation
    symbol: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialise the violation."""
        return {
            "kind": self.kind,
            "severity": self.severity,
            "message": self.message,
            "location": (
                {"line": self.location.line, "column": self.location.column}
                if self.location is not None
                else None
            ),
            "symbol": self.symbol,
            "detail": dict(self.detail),
        }


@dataclass
class SqlCicsReport:
    """Everything one run found, and everything it could not speak for.

    Attributes:
        violations: The findings, in source order.
        unchecked: One sentence per thing this run could not check, naming
            the line it gave up on and why.  A quiet report with a populated
            ``unchecked`` is not a clean program -- it is an unexamined one.
        sql_statements: ``EXEC SQL`` blocks found in the PROCEDURE DIVISION,
            precompiler declarations included.  A ``DECLARE TABLE`` or
            ``INCLUDE`` written in the DATA DIVISION is not counted: it is
            not executable, so this analyzer has nothing to say about it.
        cics_statements: ``EXEC CICS`` blocks found, handler-management
            commands included.
    """

    violations: list[SqlCicsViolation] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    sql_statements: int = 0
    cics_statements: int = 0
    #: What the run could not see (see :mod:`.caveats`). ``to_dict`` lists
    #: these, then every ``unchecked`` sentence.
    caveats: list[str] = field(default_factory=list)

    @property
    def has_violations(self) -> bool:
        """True when anything at all was found."""
        return bool(self.violations)

    def worst_severity(self) -> str | None:
        """The highest severity present, or ``None`` for a clean report."""
        for severity in (SEVERITY_ERROR, SEVERITY_WARNING, SEVERITY_INFO):
            if any(v.severity == severity for v in self.violations):
                return severity
        return None

    def violations_of_kind(self, kind: str) -> list[SqlCicsViolation]:
        """Every violation whose ``kind`` is *kind*."""
        return [v for v in self.violations if v.kind == kind]

    def to_dict(self) -> dict[str, Any]:
        """Serialise the report (backs the JSON output of the CLI)."""
        return {
            "violation_count": len(self.violations),
            "unchecked_count": len(self.unchecked),
            "worst_severity": self.worst_severity(),
            "sql_statements": self.sql_statements,
            "cics_statements": self.cics_statements,
            "violations": [v.to_dict() for v in self.violations],
            "unchecked": list(self.unchecked),
            "caveats": merge_caveats(self.caveats, self.unchecked),
        }


# ---------------------------------------------------------------------------
# Internal state
# ---------------------------------------------------------------------------


@dataclass
class _Block:
    """One paragraph, flattened into the statements it executes.

    ``name`` is the paragraph name; a parser-synthesised fragment (statements
    written before the first paragraph header) has an empty or punctuation-
    only name and is merged into the block before it, so a check written on
    the line after the SQL is not missed just because the program has no
    paragraph headers.
    """

    name: str
    statements: list[ASTNode] = field(default_factory=list)
    #: ``id()`` of the statements written directly in the paragraph (not
    #: inside an IF/EVALUATE/AT END body), i.e. the ones that always run.
    unconditional: set[int] = field(default_factory=set)
    #: Top-level statements of the paragraph, preserving branch structure.
    root_statements: list[ASTNode] = field(default_factory=list)


@dataclass
class _CicsHandlerState:
    """The CICS condition/abend handlers in effect at one point in source.

    Attributes:
        conditions: Condition name -> label, for handlers established by
            ``HANDLE CONDITION`` with a label, or ``_IGNORED`` for a condition
            named by ``IGNORE CONDITION``.  ``ERROR`` is the catch-all.
        abend_handler: Whether a ``HANDLE ABEND`` with a LABEL or PROGRAM is
            in effect.
    """

    conditions: dict[str, str] = field(default_factory=dict)
    abend_handler: bool = False

    def copy(self) -> _CicsHandlerState:
        """A snapshot, for ``PUSH HANDLE``."""
        return _CicsHandlerState(dict(self.conditions), self.abend_handler)


# ---------------------------------------------------------------------------
# The analyzer
# ---------------------------------------------------------------------------


class SqlCicsAnalyzer:
    """Lints one program unit's ``EXEC SQL`` and ``EXEC CICS`` blocks.

    Scoped to the program unit it is handed, like every other analyzer here:
    ``ast.contained_programs`` are not walked, so a caller that wants every
    unit in a file runs the analyzer once per unit.
    """

    def analyze(self, ast: CobolProgram) -> SqlCicsReport:
        """Lint *ast* and return everything found and everything skipped."""
        report = SqlCicsReport(caveats=input_caveats(ast))
        blocks, by_name = _build_blocks(ast)
        ordered = [
            (block_index, position, statement)
            for block_index, block in enumerate(blocks)
            for position, statement in enumerate(block.statements)
        ]

        sql_nodes = [s for _, _, s in ordered if isinstance(s, ExecSQLStatement)]
        cics_nodes = [s for _, _, s in ordered if isinstance(s, ExecCicsStatement)]
        report.sql_statements = len(sql_nodes)
        report.cics_statements = len(cics_nodes)

        if ast.procedure_division is None:
            report.unchecked.append(
                "this program unit has no PROCEDURE DIVISION; no EXEC SQL or "
                "EXEC CICS statement was examined"
            )
            return report
        if not sql_nodes and not cics_nodes:
            return report

        declared_names = _declared_data_names(ast)
        writers = _assignment_index(ordered)
        flow = _WriterFlow(blocks, by_name, writers)

        whenever: dict[str, str] = {}
        status_cache: dict[int, bool] = {}
        cics_state = _CicsHandlerState()
        cics_stack: list[_CicsHandlerState] = []

        for block_index, position, statement in ordered:
            if isinstance(statement, ExecSQLStatement):
                if _is_whenever(statement):
                    _apply_whenever(statement, whenever, report)
                    continue
                self._check_sql(
                    statement,
                    block_index=block_index,
                    position=position,
                    blocks=blocks,
                    by_name=by_name,
                    whenever=whenever,
                    flow=flow,
                    declared_names=declared_names,
                    status_cache=status_cache,
                    report=report,
                )
            elif isinstance(statement, ExecCicsStatement):
                self._check_cics(statement, cics_state, cics_stack, report)

        report.violations.sort(key=_violation_order)
        return report

    # -- SQL ---------------------------------------------------------------

    def _check_sql(
        self,
        statement: ExecSQLStatement,
        *,
        block_index: int,
        position: int,
        blocks: list[_Block],
        by_name: dict[str, list[int]],
        whenever: dict[str, str],
        flow: _WriterFlow,
        declared_names: set[str],
        status_cache: dict[int, bool],
        report: SqlCicsReport,
    ) -> None:
        """Grade one executable ``EXEC SQL`` block."""
        text = " ".join(statement.sql_text.split())
        upper = text.upper()

        if upper.startswith("CONNECT"):
            _check_connect(statement, upper, declared_names, report)

        if _is_singleton_select_without_into(statement, upper):
            report.violations.append(
                SqlCicsViolation(
                    kind=KIND_SELECT_WITHOUT_INTO,
                    severity=SEVERITY_BY_KIND[KIND_SELECT_WITHOUT_INTO],
                    message=(
                        "singleton SELECT has no INTO clause and no cursor, so "
                        "the row it retrieves is discarded; add INTO :host-var "
                        "(or declare a cursor and FETCH)"
                    ),
                    location=statement.location,
                    symbol="SELECT",
                    detail={"sql": text},
                )
            )

        if _is_dynamic_text_statement(statement, upper):
            _check_dynamic_sql(
                statement,
                lambda name: flow.reaching(name, block_index, position),
                declared_names,
                report,
            )

        if _is_non_executable(statement, upper):
            return

        handler = whenever.get("SQLERROR")
        if handler is not None and handler.upper() != "CONTINUE":
            return
        checked = _status_checked(block_index, position, blocks, by_name, status_cache)
        if checked is True:
            return
        if checked is None:
            line = statement.location.line if statement.location else 0
            report.unchecked.append(
                f"line {line}: EXEC SQL {_sql_label(statement)} status-check "
                "search reached its branch-exploration limit; whether "
                "SQLCODE, SQLSTATE or SQLCA is checked on every path could "
                "not be determined, so it was neither cleared nor reported"
            )
            return

        report.violations.append(
            SqlCicsViolation(
                kind=KIND_NO_SQLCODE_CHECK,
                severity=SEVERITY_BY_KIND[KIND_NO_SQLCODE_CHECK],
                message=(
                    f"EXEC SQL {_sql_label(statement)} result is never checked: "
                    "nothing after it in this paragraph (or in a paragraph it "
                    "PERFORMs or does GO TO) references SQLCODE, SQLSTATE or SQLCA before "
                    "the next SQL statement overwrites them, and no "
                    "WHENEVER SQLERROR handler is in effect; test SQLCODE "
                    "immediately after the statement"
                ),
                location=statement.location,
                symbol=_sql_label(statement),
                detail={
                    "sql": text,
                    "whenever_sqlerror": whenever.get("SQLERROR"),
                    "scope": "paragraph + PERFORMed / GO TO paragraphs",
                },
            )
        )

    # -- CICS --------------------------------------------------------------

    def _check_cics(
        self,
        statement: ExecCicsStatement,
        state: _CicsHandlerState,
        stack: list[_CicsHandlerState],
        report: SqlCicsReport,
    ) -> None:
        """Grade one ``EXEC CICS`` command, or let it update the handlers."""
        command = (statement.cics_command or "").upper()
        options = {key.upper(): value for key, value in statement.options.items()}
        line = statement.location.line if statement.location else 0

        if not command:
            report.unchecked.append(
                f"line {line}: EXEC CICS block whose command verb could not be "
                "identified; its error handling was not checked"
            )
            return
        if "EXEC" in options or "CICS" in options:
            # The collector ran past this block's END-EXEC and swallowed the
            # next one (an unterminated block, or a line truncated at column
            # 72). Whatever the option list says, it is not this command's.
            report.unchecked.append(
                f"line {line}: EXEC CICS {command} block ran into the following "
                "EXEC block, so its options could not be decomposed; its error "
                "handling was not checked"
            )
            return

        if command in _CICS_HANDLER_COMMANDS:
            _apply_cics_handler(command, options, state, stack, report, line)
            return

        if command == "ABEND":
            if not state.abend_handler:
                report.violations.append(
                    SqlCicsViolation(
                        kind=KIND_CICS_ABEND_NO_HANDLER,
                        severity=SEVERITY_BY_KIND[KIND_CICS_ABEND_NO_HANDLER],
                        message=(
                            "EXEC CICS ABEND with no HANDLE ABEND established: "
                            "the task ends with no chance to release resources "
                            "or log context; establish EXEC CICS HANDLE ABEND "
                            "LABEL(...) if the abend should be recoverable"
                        ),
                        location=statement.location,
                        symbol="ABEND",
                        detail={"options": sorted(options)},
                    )
                )
            return

        if command in CICS_NO_RESP_EXEMPT:
            return
        if "RESP" in options or "RESP2" in options or "NOHANDLE" in options:
            return
        if "ERROR" in state.conditions:
            return
        if state.conditions:
            report.unchecked.append(
                f"line {line}: EXEC CICS {command} has no RESP/NOHANDLE, and the "
                "HANDLE/IGNORE CONDITION in effect covers only "
                f"{', '.join(sorted(state.conditions))} -- nothing in the AST "
                "says which conditions this command can raise, so its error "
                "handling could not be graded"
            )
            return

        report.violations.append(
            SqlCicsViolation(
                kind=KIND_CICS_NO_RESP,
                severity=(
                    SEVERITY_INFO
                    if command in CICS_NO_RESP_LOW_RISK
                    else SEVERITY_BY_KIND[KIND_CICS_NO_RESP]
                ),
                message=(
                    f"EXEC CICS {command} has no RESP or RESP2 option, no "
                    "NOHANDLE, and no HANDLE CONDITION in effect: a condition "
                    "raised here takes the CICS default action and abends the "
                    "task; add RESP(WS-RESP) and test it against DFHRESP values"
                ),
                location=statement.location,
                symbol=command,
                detail={"options": sorted(options)},
            )
        )


# ---------------------------------------------------------------------------
# SQL helpers
# ---------------------------------------------------------------------------


def _sql_label(statement: ExecSQLStatement) -> str:
    """A short name for an SQL statement: its type, or its first word."""
    sql_type = (statement.sql_type or "").upper()
    if sql_type and sql_type != "UNKNOWN":
        return sql_type
    # The first *word*: the EXEC text collector glues a host variable's
    # colon to the word before it (``SET:WS-X = ...``).
    word = re.match(r"\s*([A-Za-z][A-Za-z0-9_-]*)", statement.sql_text)
    return word.group(1).upper() if word else "EXEC SQL"


def _is_whenever(statement: ExecSQLStatement) -> bool:
    """True for a ``WHENEVER`` directive."""
    if (statement.sql_type or "").upper() == "WHENEVER":
        return True
    return statement.sql_text.upper().lstrip().startswith("WHENEVER")


def _apply_whenever(
    statement: ExecSQLStatement,
    whenever: dict[str, str],
    report: SqlCicsReport,
) -> None:
    """Fold one ``WHENEVER`` directive into the handler state."""
    text = " ".join(statement.sql_text.split())
    match = _WHENEVER_RE.match(text)
    line = statement.location.line if statement.location else 0
    if match is None:
        report.unchecked.append(
            f"line {line}: WHENEVER directive '{text}' could not be decomposed "
            "into a condition and an action; SQL statements after it were "
            "checked as if no handler were in effect"
        )
        return
    condition = " ".join(match.group(1).split()).upper()
    whenever[condition] = " ".join(match.group(2).split()).upper()


def _is_non_executable(statement: ExecSQLStatement, upper: str) -> bool:
    """True for a precompiler declaration -- nothing to check a status of."""
    if isinstance(statement, DeclareCursorStatement):
        return True
    if _DECLARE_GLOBAL_TEMPORARY_RE.match(upper):
        # The parser files this under DECLARE TABLE, but it executes (it
        # creates the table) and sets SQLCODE like any other statement.
        return False
    if (statement.sql_type or "").upper() in _NON_EXECUTABLE_SQL_TYPES:
        return True
    if any(upper.startswith(prefix) for prefix in _NON_EXECUTABLE_PREFIXES):
        return True
    return _DECLARE_NON_EXECUTABLE_RE.match(upper) is not None


def _is_singleton_select_without_into(statement: ExecSQLStatement, upper: str) -> bool:
    """True for a ``SELECT`` that keeps nothing and feeds no cursor."""
    if isinstance(statement, DeclareCursorStatement):
        return False
    if (statement.sql_type or "").upper() != "SELECT":
        return False
    if statement.into_variables or statement.cursor_name:
        return False
    # ``into_variables`` reads ``INTO:WS-NAME`` as written by the EXEC text
    # collector since 2026-09-28; the direct text check stays as a backstop.
    # Scrubbed: ``WHERE B = 'INTO :Z'`` is a literal, not an INTO clause.
    return _INTO_HOST_VAR_RE.search(_strip_sql_literals_and_comments(upper)) is None


def _is_dynamic_text_statement(statement: ExecSQLStatement, upper: str) -> bool:
    """True for ``PREPARE`` and ``EXECUTE IMMEDIATE`` -- the text-takers."""
    sql_type = (statement.sql_type or "").upper()
    if sql_type == "PREPARE" or upper.startswith("PREPARE"):
        return True
    return _EXECUTE_IMMEDIATE_RE.match(upper) is not None


def _check_connect(
    statement: ExecSQLStatement,
    upper: str,
    declared_names: set[str],
    report: SqlCicsReport,
) -> None:
    """Report literal credentials in an ``EXEC SQL CONNECT``."""
    line = statement.location.line if statement.location else 0
    for match in _CONNECT_OPERAND_RE.finditer(upper):
        keyword = match.group(1).upper()
        operand = match.group(2).strip()
        if operand.startswith(":"):
            continue  # a host variable: exactly what should be there
        if _normalize_name(operand) in declared_names:
            # A quoted literal keeps its quotes in EXEC SQL text, so a bare
            # word here is a data item referenced without its colon. A name
            # the DATA DIVISION declares is not something to call a
            # hardcoded password.
            report.unchecked.append(
                f"line {line}: EXEC SQL CONNECT ... {keyword} {operand} names a "
                "declared data item but carries no host-variable colon; whether "
                "it is a literal or a mis-written host variable could not be "
                "determined, so it was not reported as a hardcoded credential"
            )
            continue
        what, suggestion = _CONNECT_CREDENTIAL_KEYWORDS[keyword]
        report.violations.append(
            SqlCicsViolation(
                kind=KIND_HARDCODED_CREDENTIALS,
                severity=SEVERITY_BY_KIND[KIND_HARDCODED_CREDENTIALS],
                message=(
                    f"EXEC SQL CONNECT hardcodes the {what} in {keyword}: it "
                    "ships in the source, the listing and the load module, and "
                    "rotating it means a recompile; move it to a host variable "
                    f"({keyword} {suggestion}) filled from a secured external "
                    "source"
                ),
                location=statement.location,
                symbol="CONNECT",
                detail={"keyword": keyword, "credential": what},
            )
        )


def _check_dynamic_sql(
    statement: ExecSQLStatement,
    reaching: Callable[[str], list[ASTNode]],
    declared_names: set[str],
    report: SqlCicsReport,
) -> None:
    """Trace each host variable handed to PREPARE / EXECUTE IMMEDIATE.

    One finding per host variable, however many statements wrote it: the
    defect is that untrusted text reaches this ``PREPARE``, and every writer
    that carries it there is listed in ``detail["assignments"]``. *reaching*
    names the writers whose text can still be in the item when this
    statement runs (see ``_WriterFlow``).
    """
    line = statement.location.line if statement.location else 0
    label = _sql_label(statement)
    for raw in statement.host_variables:
        name = _normalize_name(raw)
        if not name:
            continue
        assignments = reaching(name)
        if not assignments:
            report.unchecked.append(
                f"line {line}: the statement text {label} executes comes from "
                f":{raw}, which no STRING or MOVE in this program unit assigns; "
                "its content could not be traced (it may be set by ACCEPT, "
                "READ, a CALL or a copybook VALUE clause), so it was neither "
                "cleared nor reported"
            )
            continue

        unsafe: list[dict[str, Any]] = []
        for assignment in assignments:
            if isinstance(assignment, StringStatement):
                sources = [
                    operand
                    for operand in assignment.operands
                    if _normalize_name(operand) in declared_names
                ]
                if not sources:
                    # Every operand is a literal, or names something this
                    # program unit does not declare -- and the lexer dropped
                    # the quotes that would tell those two apart.
                    report.unchecked.append(
                        f"line {line}: :{raw} is built by the STRING at line "
                        f"{_line_of(assignment)}, but none of its operands names "
                        "a declared data item and the lexer drops the quotes "
                        "around a literal, so whether any of them is untrusted "
                        "could not be determined"
                    )
                    continue
                unsafe.append(
                    {
                        "kind": "STRING",
                        "line": _line_of(assignment),
                        "sources": sources,
                    }
                )
            elif isinstance(assignment, MoveStatement):
                source = (assignment.source or "").strip()
                if _is_literal(source):
                    continue  # a constant statement is not an injection path
                unsafe.append(
                    {
                        "kind": "MOVE",
                        "line": _line_of(assignment),
                        "sources": [source],
                    }
                )

        if not unsafe:
            continue
        report.violations.append(
            _concatenation_violation(
                statement,
                label=label,
                host_variable=raw,
                how=_describe_assignments(unsafe),
                detail={
                    "host_variable": raw,
                    "built_by": sorted({entry["kind"] for entry in unsafe}),
                    "sources": [
                        source for entry in unsafe for source in entry["sources"]
                    ],
                    "assignments": unsafe,
                },
            )
        )


def _describe_assignments(unsafe: list[dict[str, Any]]) -> str:
    """One phrase naming where a dynamic statement's text came from."""
    if len(unsafe) == 1:
        entry = unsafe[0]
        sources = ", ".join(entry["sources"])
        if entry["kind"] == "STRING":
            return f"concatenated by the STRING at line {entry['line']} from {sources}"
        return f"moved in from {sources} by the MOVE at line {entry['line']}"
    parts = [
        f"the {entry['kind']} at line {entry['line']} from "
        f"{', '.join(entry['sources'])}"
        for entry in unsafe
    ]
    return "assembled by " + "; ".join(parts)


def _concatenation_violation(
    statement: ExecSQLStatement,
    *,
    label: str,
    host_variable: str,
    how: str,
    detail: dict[str, Any],
) -> SqlCicsViolation:
    """Build one :data:`KIND_DYNAMIC_CONCATENATION` finding."""
    return SqlCicsViolation(
        kind=KIND_DYNAMIC_CONCATENATION,
        severity=SEVERITY_BY_KIND[KIND_DYNAMIC_CONCATENATION],
        message=(
            f"EXEC SQL {label} executes the text in :{host_variable}, which is "
            f"{how}: any value reaching that field becomes SQL, which is an "
            "injection path; use a fixed statement with parameter markers and "
            "pass the values with USING :host-var"
        ),
        location=statement.location,
        symbol=host_variable,
        detail=detail,
    )


# ---------------------------------------------------------------------------
# CICS helpers
# ---------------------------------------------------------------------------


def _apply_cics_handler(
    command: str,
    options: dict[str, str | None],
    state: _CicsHandlerState,
    stack: list[_CicsHandlerState],
    report: SqlCicsReport,
    line: int,
) -> None:
    """Fold one handler-management command into the handler state."""
    if command == "PUSH":
        # PUSH HANDLE suspends every handler in effect until the matching POP.
        stack.append(state.copy())
        state.conditions.clear()
        state.abend_handler = False
        return

    if command == "POP":
        if not stack:
            report.unchecked.append(
                f"line {line}: EXEC CICS POP HANDLE with no matching PUSH "
                "HANDLE in this program unit; the handler state after it is "
                "whatever the caller established, so commands that follow were "
                "checked as if no handler were in effect"
            )
            state.conditions.clear()
            state.abend_handler = False
            return
        restored = stack.pop()
        state.conditions = restored.conditions
        state.abend_handler = restored.abend_handler
        return

    if "ABEND" in options:
        _apply_cics_abend_handler(options, state, report, line)
        return

    if "AID" in options:
        # HANDLE AID routes attention identifiers, not conditions.
        return

    if "CONDITION" not in options:
        report.unchecked.append(
            f"line {line}: EXEC CICS {command} is neither CONDITION, ABEND nor "
            "AID; the handler state it establishes was not modelled"
        )
        return

    _apply_cics_condition_handler(command, options, state, report, line)


def _apply_cics_abend_handler(
    options: dict[str, str | None],
    state: _CicsHandlerState,
    report: SqlCicsReport,
    line: int,
) -> None:
    """Fold one ``EXEC CICS HANDLE ABEND`` command into *state*."""
    if "CANCEL" in options:
        state.abend_handler = False
    elif "LABEL" in options or "PROGRAM" in options:
        state.abend_handler = True
    elif "RESET" in options:
        report.unchecked.append(
            f"line {line}: EXEC CICS HANDLE ABEND RESET reinstates a handler "
            "established elsewhere (possibly by a caller); the abend "
            "handler state after it is "
            f"{'active' if state.abend_handler else 'unknown'}"
        )


def _apply_cics_condition_handler(
    command: str,
    options: dict[str, str | None],
    state: _CicsHandlerState,
    report: SqlCicsReport,
    line: int,
) -> None:
    """Fold one ``HANDLE/IGNORE CONDITION`` command into *state*."""
    conditions = [key for key in options if key != "CONDITION"]
    for condition in conditions:
        label = options.get(condition)
        if command == "IGNORE":
            # IGNORE CONDITION means "take no action": the condition is
            # raised, nothing abends, and execution continues at the next
            # statement. It replaces any label handler for the condition and
            # counts as handling it, exactly as a HANDLE CONDITION would.
            state.conditions[condition] = _IGNORED
        elif not label:
            # HANDLE CONDITION with a bare condition name restores the CICS
            # default action, which leaves nothing for this analyzer to credit.
            state.conditions.pop(condition, None)
        else:
            state.conditions[condition] = label
    if not conditions:
        report.unchecked.append(
            f"line {line}: EXEC CICS {command} CONDITION names no condition; the "
            "handler state it establishes was not modelled"
        )


# ---------------------------------------------------------------------------
# Traversal helpers
# ---------------------------------------------------------------------------


def _build_blocks(ast: CobolProgram) -> tuple[list[_Block], dict[str, list[int]]]:
    """Flatten the PROCEDURE DIVISION into source-ordered paragraph blocks.

    Returns the blocks and an index from paragraph *and* section name to the
    blocks that name covers, so a ``PERFORM`` of either can be followed.
    """
    blocks: list[_Block] = []
    by_name: dict[str, list[int]] = {}
    division = ast.procedure_division
    if division is None:
        return blocks, by_name

    entities: list[CobolSection | CobolParagraph] = [
        *division._sections.values(),
        *division.paragraphs,
    ]
    entities.sort(key=_line_of)

    last_section: str | None = None

    def add_paragraph(paragraph: CobolParagraph, section: str | None) -> None:
        nonlocal last_section
        name = (paragraph.paragraph_name or "").strip().upper()
        statements = list(_iter_statements(paragraph.statements))
        unconditional = {id(statement) for statement in paragraph.statements}
        if not _is_real_paragraph_name(name) and blocks and section == last_section:
            # A parser-synthesised fragment within the same section (statements
            # written before the first paragraph header get one anonymous
            # paragraph each). Merging keeps "the statements that follow it"
            # honest without absorbing a new section's leading statements.
            blocks[-1].statements.extend(statements)
            blocks[-1].unconditional |= unconditional
            blocks[-1].root_statements.extend(paragraph.statements)
            return
        index = len(blocks)
        block_name = name if _is_real_paragraph_name(name) else (section or name)
        blocks.append(
            _Block(
                name=block_name,
                statements=statements,
                unconditional=unconditional,
                root_statements=list(paragraph.statements),
            )
        )
        last_section = section
        if _is_real_paragraph_name(name):
            by_name.setdefault(name, []).append(index)
        if section:
            by_name.setdefault(section, []).append(index)

    for entity in entities:
        if isinstance(entity, CobolSection):
            section_name = (entity.section_name or "").strip().upper()
            for paragraph in entity.paragraphs:
                add_paragraph(paragraph, section_name or None)
        elif isinstance(entity, CobolParagraph):
            add_paragraph(entity, None)
    return blocks, by_name


def _is_real_paragraph_name(name: str) -> bool:
    """True when *name* is a paragraph label rather than parser punctuation."""
    return bool(name) and any(character.isalnum() for character in name)


def _iter_statements(nodes: Any) -> Iterator[ASTNode]:
    """Yield every statement under *nodes* in source (pre-)order.

    Walks AST children *and* the attributes that hold nested statements
    without parenting them, so an ``EXEC SQL`` inside an ``IF`` or an
    ``AT END`` clause is seen.
    """
    seen: set[int] = set()

    def walk(node: Any) -> Iterator[ASTNode]:
        if isinstance(node, (list, tuple)):
            for item in node:
                yield from walk(item)
            return
        if not isinstance(node, ASTNode):
            return
        if id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, CobolStatement):
            yield node
        for child in node.children:
            yield from walk(child)
        for body in iter_clause_bodies(node):
            yield from walk(body.statements)

    yield from walk(nodes)


def _continuation_tails(
    statements: Sequence[ASTNode], target: ASTNode
) -> list[Sequence[ASTNode]] | None:
    """Statement-list suffixes that execute after *target*, from the innermost
    enclosing branch outward, skipping mutually exclusive sibling branches."""
    for index, statement in enumerate(statements):
        if statement is target:
            return [statements[index + 1 :]]
        for body in iter_clause_bodies(statement):
            inner = _continuation_tails(body.statements, target)
            if inner is not None:
                return [*inner, statements[index + 1 :]]
    return None


#: Maximum number of block entries scanned while searching for a SQL status
#: check after one ``EXEC SQL`` statement. Bounds worst-case branch/GO TO
#: exploration when sibling arms reach the same targets through distinct paths.
_MAX_STATUS_SCAN_BLOCKS = 2048

_TargetMemoKey = tuple[
    tuple[int, ...],
    tuple[int, ...],
    frozenset[int],
    frozenset[tuple[int, ...]],
]


@dataclass
class _StatusScanContext:
    """Shared state for one :func:`_status_checked` traversal."""

    blocks: list[_Block]
    by_name: dict[str, list[int]]
    cache: dict[int, bool]
    active_ranges: set[tuple[int, ...]] = field(default_factory=set)
    completed: set[tuple[int, ...]] = field(default_factory=set)
    remaining: int = _MAX_STATUS_SCAN_BLOCKS
    target_memo: dict[_TargetMemoKey, str | None] = field(default_factory=dict)


def _status_checked(
    block_index: int,
    position: int,
    blocks: list[_Block],
    by_name: dict[str, list[int]],
    cache: dict[int, bool],
    visited: set[int] | None = None,
    *,
    max_blocks: int = _MAX_STATUS_SCAN_BLOCKS,
) -> bool | None:
    """True when something after *position* looks at the SQL status, False when
    every explored path ends without checking it, or ``None`` when the
    branch-exploration budget runs out before a check is found.

    "After" means later in the same branch or enclosing continuation of the
    paragraph (never a mutually exclusive ELSE/WHEN arm), or in a paragraph
    (or section) reached by a ``PERFORM`` written after it, or by an
    unconditional single-target ``GO TO`` written in the continuation (#557).
    *cache* memoises the per-statement scan.

    The search stops at the next executable ``EXEC SQL`` on the same path: it
    resets the SQLCA, so a check written after it tests *that* statement's
    outcome, not this one's.
    """
    block = blocks[block_index]
    if position < 0 or position >= len(block.statements):
        return False
    target = block.statements[position]
    tails = _continuation_tails(block.root_statements, target)
    if tails is None:
        return False
    range_visited = set(visited) if visited is not None else set()
    ctx = _StatusScanContext(
        blocks=blocks,
        by_name=by_name,
        cache=cache,
        remaining=max_blocks,
    )
    for tail in tails:
        outcome = _scan_statements(tail, ctx, range_visited=range_visited)
        if outcome == "budget":
            return None
        if outcome is not None:
            return outcome == "checked"
    return False


def _scan_target_blocks(
    indexes: list[int],
    ctx: _StatusScanContext,
    *,
    return_range: tuple[int, ...] = (),
    range_visited: set[int] | None = None,
) -> str | None:
    visited = range_visited if range_visited is not None else set()
    key: _TargetMemoKey = (
        tuple(indexes),
        return_range,
        frozenset(visited),
        frozenset(ctx.active_ranges),
    )
    if key in ctx.target_memo:
        return ctx.target_memo[key]
    outcome: str | None = None
    for index in indexes:
        if index in visited:
            continue
        if ctx.remaining <= 0:
            return "budget"
        ctx.remaining -= 1
        visited.add(index)
        outcome = _scan_statements(
            ctx.blocks[index].root_statements,
            ctx,
            return_range=return_range,
            range_visited=visited,
        )
        if outcome == "budget":
            return "budget"
        if outcome is not None:
            break
    ctx.target_memo[key] = outcome
    return outcome


def _is_exhaustive_branch(statement: ASTNode) -> bool:
    """True when *statement* is a multi-arm branch with no fallthrough path
    and every executable arm has a non-empty body scanned by
    :func:`iter_clause_bodies`."""
    if isinstance(statement, IfStatement):
        return bool(statement.then_statements and statement.else_statements)
    if isinstance(statement, EvaluateStatement):
        return (
            statement.default_when is not None
            and bool(statement.default_when.statements)
            and all(bool(group[-1].statements) for group in statement.when_groups())
        )
    return False


def _is_unconditional_termination(statement: ASTNode) -> bool:
    """True for statements that unconditionally terminate or exit the program
    unit (``STOP RUN`` and ``GOBACK``)."""
    if isinstance(statement, GobackStatement):
        return True
    if isinstance(statement, StopStatement):
        return (statement.stop_type or "").upper() == "RUN"
    return False


def _check_statement_status(statement: ASTNode, cache: dict[int, bool]) -> bool:
    """Memoised check of whether *statement* references SQL status."""
    checked = cache.get(id(statement))
    if checked is None:
        checked = _references_sql_status(statement)
        cache[id(statement)] = checked
    return checked


def _scan_clause_bodies(
    statement: ASTNode,
    ctx: _StatusScanContext,
    *,
    follow_goto: bool = True,
    return_range: tuple[int, ...] = (),
    range_visited: set[int],
) -> str | None:
    exhaustive = _is_exhaustive_branch(statement)
    arm_follow_goto = follow_goto and exhaustive
    outcomes: list[str | None] = []
    for body in iter_clause_bodies(statement):
        outcome = _scan_statements(
            body.statements,
            ctx,
            follow_goto=arm_follow_goto,
            return_range=return_range,
            range_visited=set(range_visited),
        )
        if outcome in ("checked", "budget"):
            return outcome
        outcomes.append(outcome)
    if not exhaustive or not outcomes or None in outcomes:
        return None
    if "returned" in outcomes:
        return "returned"
    if "overwritten" in outcomes:
        return "overwritten"
    return "goto"


def _scan_perform(
    statement: PerformStatement,
    ctx: _StatusScanContext,
) -> str | None:
    """Scan a ``PERFORM`` target paragraph or range.

    Returns ``"checked"``, ``"overwritten"``, ``"goto"``, or ``"budget"`` when
    the performed range terminates the caller's status search, or ``None`` when
    the range returns normally so analysis continues after the ``PERFORM``.
    """
    target_indexes = _perform_block_indexes(statement, ctx.by_name)
    range_key = tuple(target_indexes)
    if not range_key or range_key in ctx.completed or range_key in ctx.active_ranges:
        return None
    ctx.active_ranges.add(range_key)
    try:
        outcome = _scan_target_blocks(
            target_indexes,
            ctx,
            return_range=range_key,
            range_visited=set(),
        )
    finally:
        ctx.active_ranges.discard(range_key)
    if outcome is not None and outcome != "returned":
        return outcome
    if not ctx.active_ranges:
        ctx.completed.add(range_key)
    return None


def _scan_goto(
    statement: GoStatement,
    ctx: _StatusScanContext,
    return_range: tuple[int, ...],
    range_visited: set[int],
) -> str | None:
    """Scan an unconditional single-target ``GO TO`` statement.

    Returns ``"checked"`` / ``"overwritten"`` / ``"budget"`` when the target
    decides status or exhausts the exploration budget, ``"returned"`` when a
    ``GO TO`` inside a ``PERFORM ... THRU`` jumps forward to an unvisited block
    within the current performed-range invocation whose remaining range
    completes and returns normally (stopping the enclosing loop from scanning
    skipped paragraphs), and ``"goto"`` otherwise (nothing after the ``GO TO``
    or the enclosing ``PERFORM`` executes).
    """
    go_indexes = _go_to_block_indexes(statement, ctx.by_name)
    can_return = (
        bool(go_indexes)
        and set(go_indexes) <= set(return_range)
        and range_visited.isdisjoint(go_indexes)
    )
    if can_return:
        first_pos = min(return_range.index(idx) for idx in go_indexes)
        scan_indexes = list(return_range[first_pos:])
    else:
        scan_indexes = go_indexes
    outcome = _scan_target_blocks(
        scan_indexes,
        ctx,
        return_range=return_range,
        range_visited=range_visited,
    )
    if outcome is not None:
        return outcome
    return "returned" if can_return else "goto"


def _scan_statements(
    statements: Sequence[ASTNode],
    ctx: _StatusScanContext,
    *,
    follow_goto: bool = True,
    return_range: tuple[int, ...] = (),
    range_visited: set[int],
) -> str | None:
    """``"checked"`` status checked, ``"overwritten"`` SQLCA overwritten first,
    ``"returned"`` performed range returned after an in-range GO TO,
    ``"goto"`` unconditional transfer ended this sequence, ``"budget"``
    exploration budget exhausted, else ``None``."""
    for statement in statements:
        if _check_statement_status(statement, ctx.cache):
            return "checked"
        if _resets_sqlca(statement):
            return "overwritten"
        if _is_unconditional_termination(statement):
            return "goto"
        clause_outcome = _scan_clause_bodies(
            statement,
            ctx,
            follow_goto=follow_goto,
            return_range=return_range,
            range_visited=range_visited,
        )
        if clause_outcome is not None:
            return clause_outcome
        if isinstance(statement, PerformStatement):
            outcome = _scan_perform(statement, ctx)
            if outcome is not None:
                return outcome
        elif isinstance(statement, GoStatement) and not getattr(
            statement, "depending_on_variable", None
        ):
            # An unconditional single-target ``GO TO para`` hands control to
            # that paragraph (or section) for good: the check there is this
            # statement's check (#557). ``GO TO ... DEPENDING ON`` can fall
            # through when out of range and is not followed; an ALTERable
            # ``GO TO.`` is not followed either, and nothing after an
            # unconditional GO TO in this sequence runs.
            if follow_goto:
                return _scan_goto(statement, ctx, return_range, range_visited)
            return "goto"
    return None


def _go_to_block_indexes(
    statement: GoStatement, by_name: dict[str, list[int]]
) -> list[int]:
    """The blocks an unconditional single-target ``GO TO`` transfers to."""
    if getattr(statement, "depending_on_variable", None):
        return []
    targets = getattr(statement, "target_paragraphs", None) or []
    if len(targets) != 1:
        return []
    return list(by_name.get(_procedure_name(targets[0]), []))


def _resets_sqlca(statement: ASTNode) -> bool:
    """True for an executable ``EXEC SQL`` -- one that sets SQLCODE anew."""
    if not isinstance(statement, ExecSQLStatement) or _is_whenever(statement):
        return False
    upper = " ".join(statement.sql_text.split()).upper()
    return not _is_non_executable(statement, upper)


def _perform_block_indexes(
    statement: PerformStatement, by_name: dict[str, list[int]]
) -> list[int]:
    """The blocks one PERFORM runs, in source order.

    ``PERFORM A THRU C`` runs every paragraph from A through C, not just the
    two named ends: a status check in a paragraph between them is reached.
    """
    target = _procedure_name(getattr(statement, "target_paragraph", None))
    if not target:
        return []
    starts = by_name.get(target, [])
    thru = _procedure_name(getattr(statement, "thru_paragraph", None))
    if not thru or not starts:
        return list(starts)
    first = min(starts)
    ends = [index for index in by_name.get(thru, []) if index >= first]
    if not ends:
        # The range end is unknown or precedes its start; credit only the
        # two named procedures, as before.
        return sorted(set(starts) | set(by_name.get(thru, [])))
    return list(range(first, max(ends) + 1))


def _procedure_name(value: Any) -> str:
    """An upper-cased PERFORM operand, or "" when absent."""
    return value.strip().upper() if isinstance(value, str) else ""


def _references_sql_status(node: ASTNode) -> bool:
    """True when *node*'s operands name SQLCODE, SQLSTATE or SQLCA."""
    return bool(_words_of(node) & _SQL_STATUS_WORDS)


_QUOTED_LITERAL_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")


def _dict_words(node: dict[Any, Any], seen: set[int]) -> set[str]:
    if node.get("quoted"):
        return set()
    words: set[str] = set()
    for key, item in node.items():
        if key == "start" and node.get("start_quoted"):
            continue
        if key == "end" and node.get("end_quoted"):
            continue
        words |= _words_of(item, seen, _root=False)
    return words


def _words_of(
    node: Any, seen: set[int] | None = None, *, _root: bool = True
) -> set[str]:
    """Every identifier-shaped word in *node*'s own attributes (excluding
    nested statements and quoted string literals).

    Deliberately generic: statements keep their operands in differently named
    attributes (``source``, ``targets``, ``left_operand``, ``expression``,
    ``selectors``, ``using_parameters``), and a check that enumerated them
    would miss the next statement class somebody adds.
    """
    if seen is None:
        seen = set()
    if id(node) in seen:
        return set()
    if not _root and isinstance(node, CobolStatement):
        return set()
    seen.add(id(node))

    if isinstance(node, str):
        scrubbed = _QUOTED_LITERAL_RE.sub(" ", node)
        return {part.upper() for part in re.split(r"[^A-Za-z0-9_-]+", scrubbed) if part}
    if isinstance(node, (list, tuple, set)):
        words: set[str] = set()
        for item in node:
            words |= _words_of(item, seen, _root=False)
        return words
    if isinstance(node, dict):
        return _dict_words(node, seen)
    attributes = getattr(node, "__dict__", None)
    if not attributes:
        return set()
    words = set()
    for key, value in attributes.items():
        if key in ("parent", "_metadata", "_type_cache", "location"):
            continue
        words |= _words_of(value, seen, _root=False)
    return words


def _assignment_index(
    ordered: list[tuple[int, int, ASTNode]],
) -> dict[str, list[ASTNode]]:
    """Map each data item name to the STRINGs and MOVEs that write it."""
    writers: dict[str, list[ASTNode]] = {}
    for _, _, statement in ordered:
        if isinstance(statement, StringStatement):
            target = _normalize_name(statement.into_target or "")
            if target:
                writers.setdefault(target, []).append(statement)
        elif isinstance(statement, MoveStatement):
            for raw in statement.targets:
                target = _normalize_name(raw)
                if target:
                    writers.setdefault(target, []).append(statement)
    return writers


class _WriterFlow:
    """Which STRINGs and MOVEs can still be in an item at one statement.

    The program-wide answer (every writer anywhere) is the fallback. It is
    narrowed only when the item is overwritten whole, unconditionally,
    earlier in the same paragraph: a ``MOVE`` to the bare item (no
    reference modification, no subscript, not ``CORRESPONDING``) written
    directly in the paragraph, so it always runs first. That MOVE replaces
    every byte, so writers before it -- and writers elsewhere in the
    program -- cannot reach the statement. What still can:

    * the MOVE itself, and every writer between it and the statement in
      the same paragraph (conditional ones included);
    * every writer in a paragraph a ``PERFORM`` in that stretch runs,
      transitively;
    * when the paragraph-level statement holding it contains an inline
      ``PERFORM`` loop anywhere, every writer in that statement, since a
      later pass may run them before it (conservative: the loop need not
      enclose this statement).

    A ``STRING`` never cuts the trace: it leaves the bytes past what it
    transfers untouched, so earlier content can survive it.
    """

    def __init__(
        self,
        blocks: list[_Block],
        by_name: dict[str, list[int]],
        writers: dict[str, list[ASTNode]],
    ) -> None:
        self._blocks = blocks
        self._by_name = by_name
        self._writers = writers

    def reaching(self, name: str, block_index: int, position: int) -> list[ASTNode]:
        """The writers of *name* that can reach ``statements[position]``."""
        everywhere = self._writers.get(name, [])
        if not everywhere:
            return []
        block = self._blocks[block_index]
        statements = block.statements
        # The statement written directly in the paragraph that holds this
        # one (itself, when it is not nested in an IF/EVALUATE/loop).
        top = next(
            (
                index
                for index in range(position, -1, -1)
                if id(statements[index]) in block.unconditional
            ),
            None,
        )
        if top is None:
            return everywhere
        kill = next(
            (
                index
                for index in range(top - 1, -1, -1)
                if id(statements[index]) in block.unconditional
                and _overwrites_whole(statements[index], name)
            ),
            None,
        )
        if kill is None:
            return everywhere
        top_end = next(
            (
                index
                for index in range(top + 1, len(statements))
                if id(statements[index]) in block.unconditional
            ),
            len(statements),
        )
        in_loop = any(
            isinstance(node, PerformStatement) and node.inline_statements
            for node in statements[top:top_end]
        )
        stretch = statements[kill : top_end if in_loop else position]
        reached = {id(node) for node in stretch}
        visited: set[int] = set()
        pending = [node for node in stretch if isinstance(node, PerformStatement)]
        while pending:
            perform = pending.pop()
            for index in _perform_block_indexes(perform, self._by_name):
                if index in visited:
                    continue
                visited.add(index)
                for node in self._blocks[index].statements:
                    reached.add(id(node))
                    if isinstance(node, PerformStatement):
                        pending.append(node)
        return [writer for writer in everywhere if id(writer) in reached]


def _overwrites_whole(statement: ASTNode, name: str) -> bool:
    """True for a MOVE that replaces every byte of the item *name*."""
    if not isinstance(statement, MoveStatement) or statement.is_corresponding:
        return False
    return any(
        "(" not in raw and _normalize_name(raw) == name for raw in statement.targets
    )


def _declared_data_names(ast: CobolProgram) -> set[str]:
    """Every DATA DIVISION item name in this program unit, upper-cased."""
    names: set[str] = set()
    for item in ast.get_data_items():
        name = _normalize_name(getattr(item, "name", "") or "")
        if name:
            names.add(name)
    return names


def _normalize_name(raw: str) -> str:
    """Reduce a reference to the bare item name it addresses: a host-variable
    colon dropped, then ``_names.bare_item_name`` (subscript, reference
    modification and ``OF``/``IN`` qualification stripped, upper-cased), so
    ``:WS-STMT(1:80)`` and ``WS-STMT OF WS-REC`` both reduce to ``WS-STMT``.
    """
    return bare_item_name(raw.strip().lstrip(":"))


def _is_literal(source: str) -> bool:
    """True when a MOVE source is a literal rather than a data item."""
    if not source:
        return False
    if source[0] in "'\"":
        return True
    if source.upper() in _FIGURATIVE_CONSTANTS:
        return True
    return bool(re.fullmatch(r"[+-]?[0-9][0-9.]*", source))


def _line_of(node: Any) -> int:
    """The source line of *node*, or 0 when it carries no location."""
    location = getattr(node, "location", None)
    return location.line if location is not None else 0


def _violation_order(violation: SqlCicsViolation) -> tuple[int, int, str]:
    """Source order, then kind, so a report is stable run to run."""
    location = violation.location
    line = location.line if location is not None else 0
    column = location.column if location is not None else 0
    return (line, column, violation.kind)
