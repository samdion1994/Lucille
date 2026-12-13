"""The COBOL half of the lucille MCP server.

Each tool here is a typed wrapper over
:class:`~lucille.workspace.agent.tools.CobolTools` -- the
argument annotations and docstrings become the tool schemas a client sees --
and nothing else. Keeping the SDK inside ``lucille.mcp`` means a change of SDK
(its v2 renames ``FastMCP``) touches one package.

A parse can take seconds, so each call runs on a worker thread, one at a
time (:attr:`Workspace.lock`), and the event loop stays free for pings,
cancellation and other requests.

Needs the ``[mcp]`` extra: install lucille with its ``[mcp]`` extra.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, TypeAlias

import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.prompts import Prompt
from mcp.server.fastmcp.resources import FunctionResource
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from lucille import __version__
from lucille.workspace.agent import (
    ALL_TOOLS,
    DEFAULT_ANSWER_BYTES,
    PROMPTS,
    TOOL_GROUPS,
    Cancelled,
    CobolTools,
    Workspace,
    add_hints,
    fit_budget,
    select_tools,
    warm_indexes,
    wire_text,
)

#: FastMCP finds the parameter to inject the request context into by a bare
#: ``Context`` annotation; ``Context[...]`` would be taken for an argument.
#: The annotations are strings, resolved at run time against this name.
if TYPE_CHECKING:
    MCPContext: TypeAlias = Context[Any, Any, Any]
else:
    MCPContext = Context

INSTRUCTIONS = """\
Tools for answering questions about a mainframe codebase (COBOL, with the
PL/I, assembler and JCL around it) with exact parsers, instead of reading
programs by eye. COBOL programs are long, their meaning is spread across
copybooks, and byte layouts are easy to get wrong, so prefer these tools and
cite what they return. Root-wide answers carry coverage (the files read, by
language, and those no parser here reads): when it covers the question, a
short or empty list is the whole answer, with no text search needed.

Search so that nothing is missed (most wrong answers are things never
looked at, not things misread):
- Start with a tool, not a file read: program_brief (follow_calls=True for
  a transaction or flow), callers_of, dataset_users, find_statements. They
  read every file under the root; a Glob and a few Reads see only what you
  open.
- Trace every branch, not only the main path: for each program the flow
  can reach (a PF key, a menu option, an error path, an XCTL or LINK
  through a data item), run program_brief on it too, and say what it does.
- A service has more than one form. DL/I: EXEC DLI and CALL 'CBLTDLI' /
  'AIBTDLI'. DB2: EXEC SQL in programs and DSNTEP2/4, DSNTIAD, DSNTIAUL job
  steps (dataset_users on the table gives both). A call: CALL 'literal',
  CALL of a data item, EXEC CICS LINK / XCTL, and a link-edit deck that
  binds one program into another (callers_of's link_edited_into). Search
  every form before saying which programs do something; find_statements'
  other_forms counts the ones a search missed.
- Read what the tools flag and repeat it: also_declared_in (another copy
  of the program or application), control_flow_notes, unreachable code,
  caveats, implementations. These are often part of the answer.
- Name a job both by its JOB card and its file when they differ.
- Counts in your opening sentence must match the lists you give.

Every result has the same envelope:
- answer: the tool's own result. Every location is {file, line[, column]}
  in the file on disk (a copybook is named as itself), relative to the
  workspace root. Cite these as file:line.
- caveats: what could NOT be checked (an unresolved COPY, a partial parse,
  an analyzer that failed, ...). A caveat changes what the answer proves:
  say so rather than presenting an incomplete answer as complete.
- truncated: lists that were cut to the limit, with their true totals.
  Narrow the question or raise limit instead of assuming completeness.
  An answer is also kept under a size budget: a list cut to fit it says
  reason "answer budget".
- next (when present): ready-made calls that usually answer the follow-up
  question. Suggestions, not facts.
"""

#: One paragraph of guidance per tool group, sent only when a tool of the
#: group is offered (the instructions are tokens too).
_GROUP_GUIDE: dict[str, str] = {
    "core": """\
Start with program_brief to learn what a program is and touches; then
explain_symbol for a data name, callers_of for a paragraph, record_layout for
a record's bytes, lint for what is wrong, business_rules for the decisions
and calculations it implements, read_procedure for a whole paragraph, and
read_source to show the code at a cited line. slice gives only the
statements that compute a field (or that it feeds), under their paragraphs:
read it before reading a whole program to explain one value. Before you
answer, pass the checkable statements of your answer to check_claims.
find_statements searches
parsed statements (by verb, operand, literal or paragraph) in one file or
the whole root: prefer it to a text search, which matches comments and
misses copybook code.

Across programs: codebase_overview for the whole workspace, callers_of with a
program name for every CALL/LINK/XCTL to it, impact_of_change for what a
change to a copybook or a field reaches (change_scope, when the question
is what widening a field touches: every referring line, the records that
change length and the programs to recompile, in one call), where_from for where a field's
value comes from, and value_reach for which output fields (of this program
and of the datasets later job steps write) would change if a field changed:
check its evidence lines rather than re-tracing the flow by hand, and take
an empty value_reach answer as the answer (why_nothing_reached says why). codebase_overview takes language and path to look at only
the PL/I, assembler or COBOL programs, or one application's folder: pass
path when the question names an application, since the whole root is large.
program_brief with follow_calls gives every program a transaction runs,
each with the files and SQL tables it reads and writes; a callee with
several sources (a VSAM and a DB2 version) lists each under
implementations, with the JCL steps whose DDs say which one they run. The root is
indexed in the background at start; later calls reuse the index until a file
changes. PL/I and assembler programs are in
the call graph, callers_of and program_brief too; the other tools read COBOL
only.
""",
    "data": """\
Data and versions: diff_programs says what changed between two versions of a
program (behaviour, not lines); decode_record reads a data file through a
copybook's byte layout; gen_fixtures generates test data for every file,
CALL, SQL and CICS boundary a program touches, scenario by scenario.
""",
    "jcl": """\
How programs are run (needs lucille.jcl; without it these tools answer
with the install command): jobs_running for every JCL step that runs a
program, with each of its SELECT files bound to a DD and a dataset (with
follow_calls, also every program it CALLs in turn and its language) and
each of those jobs step by step: the datasets every step reads and writes,
its SORT / IDCAMS control cards, and which earlier step fed what it reads;
dataset_users for every job, step and program that reads or writes a
dataset; jcl_job to read one JCL file's jobs, steps and DD statements,
with each job's run_order (when every step runs) and, for a SORT step, its
keys and OUTREC output already mapped onto the record's fields.
program_brief names the steps that run a program under run_by.
""",
    "edit": """\
After you edit COBOL, a copybook or JCL, call check_changes before you say
the edit is done: it lists the references the edit broke (an undeclared
name, a COPY or CALL with no member, a PGM= with no program), in the edited
files and in every program that reads a changed copybook, and only those
new since HEAD. An empty findings list means nothing broke. unused_code
lists copybooks no program COPYs and programs nothing calls or runs. ask
takes a question in plain words, runs the command that answers it (value
reach, change scope, offsets, dead code, dataset lineage) and returns its
output: use it when unsure which tool fits.
""",
    "map": """\
The root has a map (lu floorplan build): floorplan_map overview names its
business parts and flows, a quick way in to an unfamiliar codebase; find and
show give the people-written description of a member or part. The map is as
old as its scan: confirm specifics with the tools above.
""",
    "scan": """\
The lu scan database (one SQLite file of every connection in the root):
entry_points lists the batch jobs and online transactions; call_tree maps
everything a job, transaction or program reaches (summary=True for the
names only); metrics ranks the programs by risk (or by blast radius,
complexity, tokens, fan-in, dead code, lint) and, given names, shows each
one's measures. The first call scans the root into .lucille/lucille-connections.db
when it is missing; later calls bring it up to date.
""",
    "cli": """\
Every other lu command: run_command runs `lu ARGS` in the root when the
command only prints (args as a list of words, e.g. ["jcl", "lint",
"jcl/JOB1.jcl"], ["cobol", "analyze", "xref", "A.cbl"]) and returns its
exit code and output (json when it prints JSON; add --json or --format json
where a command takes it). run_write_command runs the commands that write
or delete files (scan, docs, testdata, mock init / run / screens, floorplan
build, mock clean) and the --output flags; name paths under the root. Call
either with no args for its list of commands, and with [..., "--help"] for
one command's arguments. Prefer a typed tool where prefer_tool names one.
""",
}


def instructions_for(enabled: set[str]) -> str:
    """The server instructions for the tools in *enabled*."""
    parts = [INSTRUCTIONS]
    for group, names in TOOL_GROUPS.items():
        if enabled & set(names):
            parts.append(_GROUP_GUIDE[group])
    hidden = [t for t in ALL_TOOLS if t not in enabled]
    if hidden:
        parts.append(
            "Not offered by this server (start it with --tools all for "
            f"them): {', '.join(hidden)}.\n"
        )
    return "\n".join(parts)


_READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
#: run_write_command: a command may write files (``scan``, ``docs``,
#: ``mock init``) or delete them (``mock clean``).
_WRITES_FILES = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False
)
#: run_command: only commands that print; not idempotent in general (a
#: command reads the tree as it is now), so only read-only is promised.
_READS_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=False)
#: The scan database tools write .lucille/lucille-connections.db (a derived index
#: of the root) when it is missing or behind, and nothing else.
_UPDATES_SCAN_DB = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True
)

File = Annotated[
    str,
    Field(description="Source file, relative to the root"),
]
Program = Annotated[
    str | None,
    Field(description="PROGRAM-ID of a unit (default: the outermost)"),
]
Limit = Annotated[
    int | None,
    Field(description="Max list length (default 50)"),
]
OptionalFile = Annotated[
    str | None,
    Field(description="File declaring the field (default: every program)"),
]
FullPaths = Annotated[
    bool,
    Field(description="Every hit's whole path, not shared with earlier hits"),
]
Depth = Annotated[
    int | None,
    Field(description="Max program boundaries to cross (0: stay in the program)"),
]


def compact_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """*schema* without what costs tokens and tells a model nothing: the
    ``title`` pydantic derives from each name, and the ``anyOf [T, null]``
    plus ``default: null`` of an optional argument (not being ``required``
    already says it may be left out). Arguments are still validated against
    the full signature; only the advertised schema shrinks."""

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {k: walk(v) for k, v in node.items() if k != "title"}
        variants = out.get("anyOf")
        if isinstance(variants, list) and {"type": "null"} in variants:
            rest = [v for v in variants if v != {"type": "null"}]
            if len(rest) == 1 and isinstance(rest[0], dict):
                del out["anyOf"]
                out = {**rest[0], **out}
        if "default" in out and out["default"] is None:
            del out["default"]
        return out

    result: dict[str, Any] = walk(schema)
    if isinstance(schema.get("properties"), dict):
        # A property *named* title is an argument, not a schema keyword.
        result["properties"] = {
            name: walk(prop) for name, prop in schema["properties"].items()
        }
    return result


def _on_the_wire(
    tool: Callable[..., Any],
) -> Callable[..., Any]:
    """*tool* answering with the result :func:`~lucille.workspace.agent.envelope.fit_budget`
    measured: the structured copy plus a compact text copy. Left to itself,
    FastMCP pretty-prints the text copy, which made an answer cost about
    three times the budget it had been cut to."""

    async def wired(**kwargs: Any) -> CallToolResult:
        result: dict[str, Any] = await tool(**kwargs)
        return CallToolResult(
            content=[TextContent(type="text", text=wire_text(result))],
            structuredContent=result,
        )

    return wired


@dataclass(frozen=True)
class ToolSpec:
    """One tool as a client sees it: its name (also the
    :class:`~lucille.workspace.agent.tools.CobolTools` method it calls), its
    description and arguments (the schema), and whether it reports progress
    (its function then takes the request context)."""

    name: str
    doc: str
    args: tuple[inspect.Parameter, ...]
    progress: bool = False
    annotations: ToolAnnotations | None = None
    #: Whether a call takes :attr:`Workspace.lock`. A tool that only runs a
    #: child process reads nothing the server caches, so it runs beside the
    #: others and a long command leaves the server answering.
    locked: bool = True


def _arg(
    name: str,
    annotation: Any,
    description: str | None = None,
    default: Any = inspect.Parameter.empty,
) -> inspect.Parameter:
    """One argument of a tool, with its *description* (or one in
    *annotation* already); no *default*: a required argument."""
    if description is not None:
        annotation = Annotated[annotation, Field(description=description)]
    return inspect.Parameter(
        name,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        default=default,
        annotation=annotation,
    )


_ScanDb = _arg(
    "db",
    str | None,
    "Scan database under the root (default .lucille/lucille-connections.db, "
    "scanned when missing, updated when behind)",
    default=None,
)
#: The arguments run_command and run_write_command share.
_COMMAND_ARGS = (
    _arg(
        "args",
        list[str] | None,
        'The words after `lu`, e.g. ["jcl", "lint", "JOB1.jcl"] '
        "(none: list the commands)",
        default=None,
    ),
    _arg(
        "timeout_seconds",
        int | None,
        "Seconds it may run (default 600, at most 3600)",
        default=None,
    ),
)

#: Every COBOL tool, in the order a client lists them.
TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "codebase_overview",
        """The whole workspace on one page: programs (COBOL, PL/I, assembler)
        and health grades, call graph, missing programs and copybooks,
        duplicated code. language / path narrow every section to those
        programs (path: an application's folder, or a glob).""",
        (
            _arg("limit", Limit, default=None),
            _arg(
                "language",
                str | None,
                "Only programs in COBOL, PL/I or assembler",
                default=None,
            ),
            _arg(
                "path",
                str | None,
                "Only programs under this folder (or glob)",
                default=None,
            ),
        ),
        progress=True,
    ),
    ToolSpec(
        "program_brief",
        """A program on one page: interface, files and their C/R/U/D use,
        SQL tables, calls, CICS/DL/I, unreachable paragraphs, health, worst
        lint findings, the JCL steps that run it; control_flow_notes (no
        GOBACK, paragraphs run by falling through, files never OPENed or
        CLOSEd), also_declared_in (other files with this PROGRAM-ID and how
        they differ), link_edit decks; a PL/I or assembler file: its calls
        and includes. Start here; follow_calls for what a whole
        transaction or job step touches (a callee with several sources
        compares them under implementations: which one the jobs that run
        this program are set up for, by the DDs they code).""",
        (
            _arg("file", File),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
            _arg(
                "follow_calls",
                bool,
                "Also every program it runs through CALL / LINK / "
                "XCTL, each with the files and SQL tables it uses",
                default=False,
            ),
        ),
    ),
    ToolSpec(
        "explain_symbol",
        """A name's declaration (PICTURE, USAGE, offset, length, REDEFINES,
        level-88 values) and every reference with its role and paragraph.""",
        (
            _arg("file", File),
            _arg(
                "name",
                str,
                "Data, condition, paragraph or file name ('X OF Y' to qualify)",
            ),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "callers_of",
        """Every PERFORM / GO TO / fall-through into a paragraph, and whether
        it is reachable; for a PROGRAM-ID, every CALL / LINK / XCTL to it
        under the root, each caller with how the call links (call_type:
        static, dynamic, PL/I FETCHABLE) and whether it runs online, in
        batch or under IMS (runs_as, evidence in runs_as_because), and the
        load modules a link-edit deck binds it into (link_edited_into):
        quote those rather than infer them from program names.""",
        (
            _arg("name", str, "Paragraph, section or PROGRAM-ID"),
            _arg(
                "file",
                str | None,
                "File holding the paragraph; omit for a PROGRAM-ID",
                default=None,
            ),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
        ),
        progress=True,
    ),
    ToolSpec(
        "impact_of_change",
        """What a change reaches: for a copybook, every program COPYing it
        (each site says COPY or EXEC SQL INCLUDE: only the INCLUDEs go
        through the DB2 precompiler; commented_out lists programs whose only
        COPY of it is on a comment line, so they are not affected, and
        not_affected the programs beside them that do not copy it); for a
        field, everything its value
        flows into across programs, files, CALLs and DB2 columns.""",
        (
            _arg("name", str, "Copybook member or data item"),
            _arg("file", OptionalFile, default=None),
            _arg("program", Program, default=None),
            _arg("depth", Depth, default=None),
            _arg("limit", Limit, default=None),
            _arg("full_paths", FullPaths, default=False),
        ),
        progress=True,
    ),
    ToolSpec(
        "where_from",
        """Where a field's value comes from across programs: the fields,
        datasets, DB2 columns and CALL arguments that flow into it.""",
        (
            _arg("field", str, "Data item ('X OF Y' when it repeats)"),
            _arg("file", OptionalFile, default=None),
            _arg("program", Program, default=None),
            _arg("depth", Depth, default=None),
            _arg("limit", Limit, default=None),
            _arg("full_paths", FullPaths, default=False),
        ),
        progress=True,
    ),
    ToolSpec(
        "value_reach",
        """Answers "if input field X changes, which output fields change?", in this
        program's records and in the datasets later job steps write. Follows
        the value in the order each program runs (PERFORM order, overwrites,
        clears, never-performed paragraphs, decisions on known values) and
        on through the JCL datasets, byte by byte, whatever the next program
        calls the field. Each reached WRITE carries evidence: the chain of
        statements (file:line) that carries the value there. An empty answer
        is a result, with why_nothing_reached saying where the value went
        and where it was overwritten; impact_of_change lists every place a
        value could ever flow, so it will name fields this correctly leaves
        out. Name the program that reads the input (program) when the field
        is declared in several, or the input dataset (dataset) to follow
        every job that reads it: "which jobs' reports change if field X of
        dataset D changes?" in one call.""",
        (
            _arg("field", str, "Data item that changes ('X OF Y' when it repeats)"),
            _arg("file", OptionalFile, default=None),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
            _arg(
                "dataset",
                str | None,
                "Input dataset whose record holds field: start in "
                "every program a JCL step reads it with (every job using it)",
                default=None,
            ),
        ),
        progress=True,
    ),
    ToolSpec(
        "record_layout",
        """A record's byte map: every field with PICTURE, USAGE, offset,
        length, OCCURS, REDEFINES and level-88 values.""",
        (
            _arg("file", File),
            _arg("record", str, "Record, group or FD name"),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "lint",
        """Every lint rule over a program in one pass; findings worst first,
        each with its location.""",
        (
            _arg("file", File),
            _arg(
                "rules",
                list[str] | None,
                "Rule ids to run (default: all)",
                default=None,
            ),
            _arg(
                "min_severity",
                str | None,
                "Lowest severity to report: error, warning or info",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "read_source",
        """Numbered source lines around file:line (at most 200).""",
        (
            _arg("file", str, "File to read, relative to the workspace root"),
            _arg("line", int, "1-based line to centre on", default=1),
            _arg("before", int, "Lines to show before", default=10),
            _arg("after", int, "Lines to show after", default=10),
        ),
    ),
    ToolSpec(
        "read_procedure",
        """One whole paragraph or section, numbered, COPY lines cited in
        their copybook.""",
        (
            _arg("file", File),
            _arg("name", str, "Paragraph or section"),
            _arg("program", Program, default=None),
        ),
    ),
    ToolSpec(
        "find_statements",
        """Parsed statements matching every filter given (copybook code
        included, comments not), in one file or under the root. With
        operand (a data item, file or DB2 table, qualified or not),
        programs_by_role counts the programs that change it and those that
        only read it.""",
        (
            _arg(
                "verb",
                str | None,
                "Verb or its start: WRITE, EXEC CICS, EXEC SQL SELECT",
                default=None,
            ),
            _arg(
                "operand",
                str | None,
                "Data or file name used by the statement",
                default=None,
            ),
            _arg(
                "role",
                str | None,
                "Operand role: read, write, condition, ...",
                default=None,
            ),
            _arg("literal", str | None, "Text on the statement's line", default=None),
            _arg(
                "paragraph",
                str | None,
                "Only statements in this paragraph",
                default=None,
            ),
            _arg(
                "file",
                str | None,
                "Only this file (default: the whole root)",
                default=None,
            ),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
        ),
        progress=True,
    ),
    ToolSpec(
        "change_scope",
        """Everything a change to one field's declaration (a widening, a
        new PICTURE) touches, in one answer: every line under the root that
        refers to it (copybook lines in the copybook; declarations, comments
        and look-alike names left out), every 01 / 77 record holding it,
        whose length changes, and every program to recompile because it
        declares the field, directly or through nested copybooks. A field a
        COPY ... REPLACING renames is found under either spelling.""",
        (
            _arg(
                "field",
                str,
                "Data item, as a program or its copybook spells "
                "it ('X OF Y' when it repeats)",
            ),
            _arg(
                "program",
                str | None,
                "Only this PROGRAM-ID's declarations",
                default=None,
            ),
            _arg(
                "copybook",
                str | None,
                "Only the declaration in this copybook (member "
                "name), when two copybooks declare the same name",
                default=None,
            ),
        ),
        progress=True,
    ),
    ToolSpec(
        "slice",
        """Only the statements of one program that can affect a field (or
        that it affects), with the IFs they run under, each cited.""",
        (
            _arg("file", File),
            _arg("field", str, "Data item ('X OF Y' when it repeats)"),
            _arg(
                "direction",
                str,
                "backward: what feeds it; forward: what it feeds",
                default="backward",
            ),
            _arg("program", Program, default=None),
            _arg("limit", Limit, default=None),
            _arg(
                "aliases", bool, "Also follow inexact REDEFINES aliases", default=False
            ),
        ),
    ),
    ToolSpec(
        "check_claims",
        """Check statements of a draft answer: each confirmed, contradicted
        (with evidence) or not checkable (with why).""",
        (
            _arg(
                "claims",
                list[dict[str, Any]],
                "Each {kind, subject, object, file?, program?}; kind: "
                "calls, copies, performs, unreachable, reachable, writes_field, "
                "sets_only_in, reads_dataset, writes_dataset, flows_to",
            ),
        ),
        progress=True,
    ),
    ToolSpec(
        "business_rules",
        """A program's decisions, validations and calculations as decision
        tables, with inputs, outputs, guards and locations.""",
        (
            _arg("file", File),
            _arg("program", Program, default=None),
            _arg(
                "kind", str | None, "decision, validation or calculation", default=None
            ),
            _arg(
                "procedure",
                str | None,
                "Only rules in this paragraph or section",
                default=None,
            ),
            _arg(
                "include_technical",
                bool,
                "Include FILE STATUS / EOF / SQLCODE rules",
                default=False,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "diff_programs",
        """What changed in behaviour between two versions of a program:
        interface, files, data items, paragraphs and statements.""",
        (
            _arg("old_file", str, "The earlier version, relative to the root"),
            _arg("new_file", str, "The later version, relative to the root"),
            _arg("old_program", Program, default=None),
            _arg("new_program", Program, default=None),
            _arg(
                "category", str | None, "program, file, data or procedure", default=None
            ),
            _arg(
                "rename_threshold",
                float | None,
                "Similarity counted as a rename (default 0.8)",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "decode_record",
        """Decode a data file's records through a copybook layout (COMP-3,
        binary, zoned, EBCDIC); without a data file, the layout and views.""",
        (
            _arg("copybook", str, "Copybook or program with the layout"),
            _arg(
                "data_file",
                str | None,
                "Data file (omit for the layout only)",
                default=None,
            ),
            _arg(
                "record",
                str | None,
                "01 record to use when the copybook has several",
                default=None,
            ),
            _arg("view", str | None, "REDEFINES view to read through", default=None),
            _arg("skip", int, "Records to skip first", default=0),
            _arg(
                "max_records",
                int | None,
                "Records to decode (default 10)",
                default=None,
            ),
            _arg("fields", list[str] | None, "Only these fields", default=None),
            _arg("charset", str | None, "ascii or ebcdic", default=None),
            _arg("endian", str | None, "auto, big, little or native", default=None),
            _arg(
                "record_format",
                str | None,
                "fixed, variable, variable-bare or auto",
                default=None,
            ),
            _arg(
                "record_separator",
                str | None,
                "none, or newline between records",
                default=None,
            ),
            _arg(
                "record_length",
                int | None,
                "LRECL when not the layout's length",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "gen_fixtures",
        """Test-data scenarios for a program: values for every mocked file,
        CALL, SQL and CICS boundary, and what to assert afterwards.""",
        (
            _arg("file", File),
            _arg("program", Program, default=None),
            _arg("mode", str, "happy, branches or all", default="happy"),
            _arg(
                "seed",
                int | None,
                "Random seed (default: lucille.toml, else 0)",
                default=None,
            ),
            _arg(
                "rows",
                int | None,
                "Rows per READ / FETCH sequence (default 3)",
                default=None,
            ),
            _arg(
                "scenario",
                str | None,
                "Only scenarios whose name contains this",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "jobs_running",
        """Every JCL step that runs a program, each SELECT file bound to its
        DD and dataset, DDs the step does not code, and each job step by
        step (datasets read and written, SORT / IDCAMS control cards, which
        step feeds which); with follow_calls,
        the COBOL, PL/I and assembler code the step runs through CALLs.""",
        (
            _arg("program", str, "Program name, as PGM= names it"),
            _arg("limit", Limit, default=None),
            _arg(
                "follow_calls",
                bool,
                "Also list every program it CALLs / LINKs / XCTLs "
                "in turn, with its language",
                default=False,
            ),
        ),
    ),
    ToolSpec(
        "dataset_users",
        """Every job, step and program that uses a dataset or DB2 table, and
        whether it reads, creates, extends or writes it; jobs_by_effect
        counts the jobs that change it and those that only read it. For a
        table: DSNTEP2/4, DSNTIAD and DSNTIAUL steps' SQL, and sql_programs
        (the COBOL programs whose EXEC SQL changes or only reads it).""",
        (
            _arg("dataset", str, "Dataset name; z/OS wildcards %, *, ** allowed"),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "jcl_job",
        """One JCL file's jobs, steps and DD statements, procedures
        expanded, with the COBOL source of each program run. Each job has
        ``run_order``: the steps in order with when each runs (its COND in
        words), worth stating in any description of the job. A SORT step
        whose input a COBOL program reads has ``sort_layout``: the sort
        keys, INCLUDE tests and OUTREC output in field names, the input
        bytes not copied, and the layout the output is read through.""",
        (
            _arg("file", str, "JCL file, relative to the workspace root"),
            _arg(
                "job",
                str | None,
                "Only the job of this name (default: every job)",
                default=None,
            ),
            _arg(
                "step", str | None, "Only this step (STEP or INVOKE.STEP)", default=None
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "check_changes",
        """References an edit broke: undeclared names, COPY / CALL / PGM= /
        PROC with nothing to resolve to, in each changed program, copybook
        or JCL and in every program or job that reads a changed copybook or
        runs a changed program. Inside git, only findings new since the
        baseline; summary counts them by severity. Run it after every edit
        to COBOL or JCL.""",
        (
            _arg(
                "files",
                list[str] | None,
                "Changed files, relative to the root (default: "
                "what git reports changed)",
                default=None,
            ),
            _arg(
                "since",
                str | None,
                "Git ref: check what changed since its merge base "
                "and compare with it (default: HEAD)",
                default=None,
            ),
            _arg(
                "report_all",
                bool,
                "Every finding in the checked files, not only new",
                default=False,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "unused_code",
        """Copybooks no program COPYs, and programs nothing CALLs, LINKs or
        XCTLs and no JCL step runs (JCL read with lucille.jcl); the JCL
        entry points are listed apart. Unreachable paragraphs inside one
        program are lint's job.""",
        (
            _arg(
                "path",
                str | None,
                "Folder under the root (default: the whole root)",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "ask",
        """Answer a plain question by running the command that fits it: a
        field and input dataset -> value reach across the jobs, a field being
        widened -> change scope, a program's offsets or dead code, a
        dataset -> its writer and reader job steps. Each command run is
        returned with its exact output; an empty ran list means the question
        names no field, dataset or program declared here.""",
        (
            _arg("question", str, "The question, in plain words"),
            _arg(
                "max_lines",
                int | None,
                "Lines kept of each command's output (default 80)",
                default=None,
            ),
        ),
    ),
    ToolSpec(
        "floorplan_map",
        """The map lu floorplan build wrote: the codebase's parts, its
        members (programs, copybooks, jobs, maps) and CICS transactions, as
        named by whoever described the map. command overview lists the parts
        and flows; find searches names and descriptions (query); show gives
        one item (id: n:<part>, f:<path>, r:<n>, 'TRAN <id>' or a member
        name) with what it uses and what uses it; path gives the shortest
        chain of calls, copies and data from id to to; impact lists what a
        change to id reaches; crud gives its row or column of the
        create/read/update/delete matrix; facts gives what the map's scan
        database records about id (or each name in query).""",
        (
            _arg("command", str, "overview, find, show, path, impact, crud or facts"),
            _arg(
                "query",
                str | None,
                "find: the words to look for; facts: names",
                default=None,
            ),
            _arg(
                "id",
                str | None,
                "show / path / impact / crud / facts: the item",
                default=None,
            ),
            _arg("to", str | None, "path: the item to reach", default=None),
            _arg(
                "kind",
                str | None,
                "find: only module, file, endpoint, symbol (or function) or external",
                default=None,
            ),
            _arg("limit", Limit, default=None),
        ),
    ),
    ToolSpec(
        "entry_points",
        """The batch jobs (JCL jobs running application programs) and online
        transactions (CSD transactions, CICS programs, IMS message programs,
        MQ listeners) the lu scan database records, each with its programs;
        by_kind counts them. The root is scanned into
        .lucille/lucille-connections.db first when it is missing.""",
        (
            _arg(
                "kind",
                list[str] | None,
                "Only these kinds: batch_job, cics_transaction, cics_program, "
                "ims_transaction, mq_listener, program_entry",
                default=None,
            ),
            _ScanDb,
            _arg("limit", Limit, default=None),
        ),
        annotations=_UPDATES_SCAN_DB,
        locked=False,
    ),
    ToolSpec(
        "call_tree",
        """Everything a batch job, TRANSID or program reaches, from the lu
        scan database: the programs, REXX execs and copybooks it runs, calls
        and includes (walked), and the PROCs, datasets, files, DB2 tables,
        IMS segments, CICS files, MQ / DL/I calls and utilities they name.
        summary=True gives only the names reached, by category.""",
        (
            _arg("names", list[str], "Job names, TRANSIDs or programs"),
            _arg("depth", int | None, "Levels to walk (default 50)", default=None),
            _arg(
                "summary",
                bool,
                "Only the names reached, by category, not the tree",
                default=False,
            ),
            _ScanDb,
        ),
        annotations=_UPDATES_SCAN_DB,
        locked=False,
    ),
    ToolSpec(
        "metrics",
        """Measures from the lu scan database. No names: what was scanned,
        files not read whole or changed since, and the programs ranked by
        risk (or by). With names (program, job, copybook, dataset or
        COPYBOOK.FIELD): each one's size and token cost, complexity, dead
        code, blast radius, what a test must mock, test status, risk,
        whether nothing uses it, and its lint findings. unreachable=True:
        every program no entry point reaches.""",
        (
            _arg("names", list[str] | None, "What to show", default=None),
            _arg(
                "by",
                str | None,
                "Rank by risk, blast, complexity, tokens, fan-in, dead or lint",
                default=None,
            ),
            _arg("top", int | None, "Programs ranked (default 10)", default=None),
            _arg(
                "minimum",
                int | None,
                "With by: drop ranked programs whose value is below this",
                default=None,
            ),
            _arg(
                "unreachable",
                bool,
                "Every program no entry point reaches (the overview caps it)",
                default=False,
            ),
            _arg(
                "fields",
                bool,
                "Every field of a copybook, and every lint error and warning",
                default=False,
            ),
            _ScanDb,
        ),
        annotations=_UPDATES_SCAN_DB,
        locked=False,
    ),
    ToolSpec(
        "run_command",
        """Run a lu command that only prints, in the workspace root: `lu
        ARGS`, as on the command line (jcl lint / analyze / parse, cobol
        analyze / check / parse / lint, pl1, asm, mock suites / explain /
        dependencies / lint, floorplan query, cache info, ...). Returns
        exit_code and the output: json when the command prints JSON, else
        stdout, with stderr's end. No args: the commands offered. [...,
        "--help"]: one command's arguments. A command or flag that writes
        files (scan, docs, testdata, mock run, --output) needs
        run_write_command.""",
        _COMMAND_ARGS,
        annotations=_READS_ONLY,
        locked=False,
    ),
    ToolSpec(
        "run_write_command",
        """Run any lu command in the workspace root, including those that
        write or delete files: scan, docs, testdata, defs, init, mock init /
        run / generate / screens / app / job / datasets / clean, floorplan
        build, and --output flags. Otherwise as run_command (prefer it for a
        command that only prints). No args: every command offered. Paths
        must stay under the root; servers that run until stopped and cache
        clear (it deletes the per-user cache outside the root) are not
        offered.""",
        _COMMAND_ARGS,
        annotations=_WRITES_FILES,
        locked=False,
    ),
)

#: The tools whose calls do not take the workspace lock (ToolSpec.locked).
_UNLOCKED = frozenset(spec.name for spec in TOOLS if not spec.locked)

#: The tools that promise to write nothing (readOnlyHint): while one runs,
#: the scan database is read as it is (``scope_store.read_only``).
_READ_ONLY_TOOLS = frozenset(
    spec.name for spec in TOOLS if (spec.annotations or _READ_ONLY).readOnlyHint
)

#: The argument FastMCP injects the request context into, last.
_CONTEXT = _arg("ctx", MCPContext | None, default=None)

#: The arguments of each tool's CobolTools method, in order: the tool calls
#: it positionally, whatever order its own arguments are listed in.
_METHOD_ARGS: dict[str, tuple[str, ...]] = {
    spec.name: tuple(inspect.signature(getattr(CobolTools, spec.name)).parameters)[1:]
    for spec in TOOLS
}

#: build_server's ``off_loop``: runs a tool's call on a worker thread.
OffLoop: TypeAlias = Callable[
    [str, Callable[[], dict[str, Any]], "MCPContext | None"],
    Awaitable[dict[str, Any]],
]


def _tool_function(
    spec: ToolSpec, tools: CobolTools, off_loop: OffLoop
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """The async function FastMCP serves for *spec*: its name, signature and
    docstring make the tool's schema, and a call runs the CobolTools method
    through *off_loop*."""
    signature = inspect.Signature(
        [*spec.args, _CONTEXT] if spec.progress else list(spec.args),
        return_annotation=dict[str, Any],
    )
    method_args = _METHOD_ARGS[spec.name]

    async def tool(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        values = bound.arguments
        # Looked up per call, as a patched method is.
        method = getattr(tools, spec.name)
        return await off_loop(
            spec.name,
            lambda: method(*(values[name] for name in method_args)),
            values.get("ctx"),
        )

    tool.__name__ = tool.__qualname__ = spec.name
    tool.__doc__ = inspect.cleandoc(spec.doc)
    tool.__signature__ = signature  # type: ignore[attr-defined]
    tool.__annotations__ = {
        p.name: p.annotation for p in signature.parameters.values()
    } | {"return": signature.return_annotation}
    return tool


def _register(
    server: FastMCP,
    tool: Callable[..., Any],
    annotations: ToolAnnotations | None = None,
) -> None:
    """Add *tool* (read-only unless *annotations* says otherwise), with a
    compact schema, answering on the wire."""
    server.add_tool(tool, annotations=annotations or _READ_ONLY, structured_output=True)
    registered = server._tool_manager.get_tool(tool.__name__)
    if registered is not None:
        registered.parameters = compact_schema(registered.parameters)
        registered.fn = _on_the_wire(registered.fn)
        # An argument the tool does not have (``name`` for ``names``) is an
        # error, not dropped: the answer would be for another question.
        model = registered.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)


def build_server(
    workspace: Workspace,
    tools_spec: str | None = "all",
    max_answer_bytes: int | None = DEFAULT_ANSWER_BYTES,
) -> FastMCP:
    """An MCP server answering about *workspace*, not yet running, offering
    the tools *tools_spec* selects (:func:`~lucille.workspace.agent.tool_groups.select_tools`), each result cut
    to *max_answer_bytes* (:func:`~lucille.workspace.agent.envelope.fit_budget`; None or 0: no
    budget) and given next-step hints (:mod:`lucille.workspace.agent.hints`)."""
    enabled = select_tools(tools_spec, workspace)
    tools = CobolTools(workspace)
    server = FastMCP(
        "lucille", instructions=instructions_for(enabled), log_level="WARNING"
    )
    # serverInfo.version: FastMCP takes no version and the low-level server
    # then reports the MCP SDK's own (1.30.0), not this package's.
    server._mcp_server.version = __version__

    async def off_loop(
        name: str,
        call: Callable[[], dict[str, Any]],
        ctx: MCPContext | None = None,
    ) -> dict[str, Any]:
        # Taken here, on the event loop: the reporter is called from the
        # worker thread *and* from the warm-up thread, which anyio did not
        # start and so cannot reach the loop without the token.
        reporter = (
            _progress_reporter(ctx, anyio.lowlevel.current_token()) if ctx else None
        )

        cancel = threading.Event()

        def unlocked() -> dict[str, Any]:
            with workspace.cancel_scope(cancel):
                if cancel.is_set():  # cancelled while queued for a worker
                    raise Cancelled("the request was cancelled")
                result = call()
            add_hints(name, result, enabled)
            return fit_budget(result, max_answer_bytes)

        def locked() -> dict[str, Any]:
            # The parse cache and the stdout redirect are process-wide.
            with workspace.lock:
                if cancel.is_set():  # cancelled while queued for the lock
                    raise Cancelled("the request was cancelled")
                workspace.progress = reporter
                workspace.cancel = cancel
                workspace.read_only = name in _READ_ONLY_TOOLS
                try:
                    result = call()
                finally:
                    workspace.progress = None
                    workspace.cancel = None
                    workspace.read_only = False
            # Hints first: they are a few dozen bytes the budget leaves be.
            add_hints(name, result, enabled)
            return fit_budget(result, max_answer_bytes)

        # A cancelled request answers at once; its thread stops at the next
        # file it would read (Workspace.check_cancelled, #59) and releases
        # the lock to the next call, keeping no partial index.
        try:
            result: dict[str, Any] = await anyio.to_thread.run_sync(
                unlocked if name in _UNLOCKED else locked, abandon_on_cancel=True
            )
        except anyio.get_cancelled_exc_class():
            cancel.set()
            raise
        return result

    for tool_spec in TOOLS:
        if tool_spec.name in enabled:
            _register(
                server,
                _tool_function(tool_spec, tools, off_loop),
                tool_spec.annotations,
            )
    server.add_resource(
        FunctionResource.from_function(
            lambda: wire_text(server_status(workspace)),
            uri=STATUS_URI,
            name="server_status",
            description="What the server holds and has done: facts, caches, "
            "warm-up, the last compute",
            mime_type="application/json",
        )
    )
    for spec in PROMPTS:
        server.add_prompt(
            Prompt.from_function(
                spec.function, name=spec.name, description=spec.description
            )
        )
    return server


#: The status resource (#65): a resource, not a tool, so it costs no tool
#: definition in every model turn.
STATUS_URI = "lucille://status"


def _snapshot(read: Callable[[], Any], tries: int = 5) -> Any:
    for _ in range(tries - 1):
        try:
            return read()
        except RuntimeError:  # changed size during iteration (no GIL)
            continue
    return read()


def server_status(workspace: Workspace) -> dict[str, Any]:
    """What a status view shows (#65), read without the workspace lock: a
    snapshot, never a wait behind a running call."""
    store = workspace.facts_store
    return {
        "version": __version__,
        "root": str(workspace.root),
        "busy": workspace.lock.locked(),
        "parsed_programs_cached": len(workspace._cache),
        "indexes_built": _snapshot(lambda: sorted(workspace._indexes)),
        "facts": store.status() if store is not None else None,
    }


#: Seconds between two progress notifications while an index is built.
PROGRESS_INTERVAL = 1.0


def _progress_reporter(
    ctx: MCPContext,
    token: Any = None,
) -> Callable[[float, float | None, str], None]:
    """A reporter any thread may call, forwarding to *ctx* on the event loop
    *token* names at most once a :data:`PROGRESS_INTERVAL`. Without a
    progress token from the client, ``report_progress`` sends nothing."""
    last = [0.0]

    def report(done: float, total: float | None, message: str) -> None:
        now = time.monotonic()
        if now - last[0] < PROGRESS_INTERVAL:
            return
        last[0] = now
        anyio.from_thread.run(ctx.report_progress, done, total, message, token=token)

    return report


def run_stdio(
    workspace: Workspace,
    tools_spec: str | None = "auto",
    max_answer_bytes: int | None = DEFAULT_ANSWER_BYTES,
    *,
    warm_up: bool = True,
    mock_timeout: int | None = None,
) -> None:
    """Serve *workspace* over stdio until the client disconnects; with
    *warm_up*, every program's facts are computed in the background meanwhile,
    so the first cross-program question finds them ready. With
    *mock_timeout*, the lucille.mock runners are served too, each call allowed
    that many seconds."""
    server = build_server(workspace, tools_spec, max_answer_bytes)
    if mock_timeout is not None:
        from lucille.mcp.mock import add_mock_tools

        add_mock_tools(server, workspace.root, mock_timeout)
    if warm_up:
        warm_indexes(workspace)
    anyio.run(_serve_stdio, server)


async def _serve_stdio(server: FastMCP) -> None:
    """``FastMCP.run("stdio")``, except that end of input waits for the
    answers still owed: the SDK ends the session as soon as stdin closes and
    drops a request in flight, so a client that writes its requests and
    closes stdin lost the last answer (CMD-C8)."""
    import sys
    from io import TextIOWrapper

    from mcp.server.stdio import stdio_server

    owed = _OwedAnswers()
    raw_stdin = TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    raw_stdout = TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    stdin = _DrainingInput(anyio.wrap_file(raw_stdin), owed)
    stdout = _AnsweringOutput(anyio.wrap_file(raw_stdout), owed)
    try:
        async with stdio_server(stdin, stdout) as (read_stream, write_stream):  # type: ignore[arg-type]
            await server._mcp_server.run(
                read_stream,
                write_stream,
                server._mcp_server.create_initialization_options(),
            )
    finally:
        for wrapper in (raw_stdout, raw_stdin):
            try:
                wrapper.detach()
            except (OSError, ValueError):
                pass


#: Seconds end of input waits for the answers still owed before the server
#: ends anyway: past the longest call a client can make (a mock run's
#: default timeout is 1800 s).
DRAIN_LIMIT_SECONDS = 2400.0


class _OwedAnswers:
    """The ids of the requests read and not yet answered (or cancelled)."""

    def __init__(self) -> None:
        self._ids: set[str] = set()
        self._settled = anyio.Event()
        self._settled.set()

    def read(self, line: str) -> None:
        message = _json_object(line)
        if message is None:
            return
        method = message.get("method")
        if method == "notifications/cancelled":
            params = message.get("params")
            if isinstance(params, dict):
                self._discard(params.get("requestId"))
        elif _is_request(message):
            self._ids.add(json.dumps(message["id"]))
            if self._settled.is_set():
                self._settled = anyio.Event()

    def written(self, text: str) -> None:
        message = _json_object(text)
        if message is not None and "method" not in message:
            self._discard(message.get("id"))

    def _discard(self, request_id: object) -> None:
        self._ids.discard(json.dumps(request_id))
        if not self._ids:
            self._settled.set()

    async def settled(self) -> None:
        await self._settled.wait()


def _is_request(message: dict[str, Any]) -> bool:
    """Whether the SDK will answer *message* with a response carrying its id.
    One that fails its request validation (no ``"jsonrpc": "2.0"``, a
    ``params`` that is not an object or null, an id that is not a string or an
    integer) only gets a log notification, so it is never owed (#335)."""
    request_id = message.get("id")
    params = message.get("params")
    return (
        message.get("jsonrpc") == "2.0"
        and isinstance(message.get("method"), str)
        and isinstance(request_id, str | int)
        and not isinstance(request_id, bool)
        and (params is None or isinstance(params, dict))
    )


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class _DrainingInput:
    """stdin's lines; at end of input, ends only once every request read has
    been answered, so the session stays open for the answers in flight."""

    def __init__(self, lines: Any, owed: _OwedAnswers) -> None:
        self._lines = lines.__aiter__()
        self._owed = owed

    def __aiter__(self) -> _DrainingInput:
        return self

    async def __anext__(self) -> str:
        try:
            line: str = await self._lines.__anext__()
        except StopAsyncIteration:
            # Bounded: an answer the SDK never writes must not keep the
            # process alive after the client has gone (#335).
            with anyio.move_on_after(DRAIN_LIMIT_SECONDS):
                await self._owed.settled()
            raise
        self._owed.read(line)
        return line


class _AnsweringOutput:
    """stdout, noting each answer after flushing it."""

    def __init__(self, out: Any, owed: _OwedAnswers) -> None:
        self._out = out
        self._owed = owed

    async def write(self, text: str) -> None:
        await self._out.write(text)
        await self._out.flush()
        self._owed.written(text)

    async def flush(self) -> None:
        await self._out.flush()
