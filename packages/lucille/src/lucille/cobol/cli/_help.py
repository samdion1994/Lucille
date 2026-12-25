"""The top-level ``lu cobol --help`` screen and command-name suggestions.

argparse lists subcommands as one flat block in registration order, which at
40+ commands buries the three a new user needs. The top-level parser prints
them grouped by task instead (:data:`COMMAND_GROUPS`), followed by a quick
start, the exit-code convention and where defaults come from. Each
subcommand's own ``--help`` is untouched.

``tests/unit/cli/test_cli_help_overview.py`` pins that every registered
subcommand sits in exactly one group, so a new subcommand cannot be left out
of the overview.
"""

from __future__ import annotations

import argparse
import difflib
from typing import TypeAlias

#: ``(group title, ((command, one-line summary), ...))``, in display order.
COMMAND_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Parse and preprocess",
        (
            ("parse", "parse one program to AST JSON (the default command)"),
            ("batch", "parse many programs in parallel"),
            ("expand", "expand COPY statements (copybooks)"),
            ("preprocess", "fixed-format source to free-form text"),
            ("format", "format COBOL source from its parsed AST"),
            ("tokenize", "the lexer's token stream"),
        ),
    ),
    (
        "Lint and CI",
        (
            ("lint", "run every checker in one pass (text, json, sarif, github)"),
            ("rename", "safely rename a data item, paragraph, section, or file"),
            ("scan", "run analyzers over a whole source tree, with a cache"),
            ("config", "show the effective lucille.toml and where it came from"),
        ),
    ),
    (
        "Analyze one program",
        (
            ("dead-code", "unreachable paragraphs and sections"),
            ("unused-variables", "data items never referenced"),
            ("program-flow", "control-flow graph (PERFORM, GO TO, CALL)"),
            ("recursion-check", "PERFORM / GO TO cycles, recursive CALLs"),
            ("complexity", "cyclomatic complexity per paragraph"),
            ("health", "composite technical-debt score"),
            ("redundancy", "dead code, unused data and duplicated paragraphs"),
            ("io-sequence", "OPEN / READ / WRITE / CLOSE ordering"),
            ("move-type-check", "MOVE category compatibility"),
            ("linkage-check", "LINKAGE items vs CALL / ENTRY USING"),
            ("sql-cics-check", "embedded SQL and CICS pitfalls"),
            ("pii", "classify PII / sensitive fields and flag unmasked outputs"),
            ("dclgen-check", "SQL host variables vs DCLGEN columns"),
            ("analyze", "dynamic CALL targets"),
            ("language-env", "intrinsic functions and LE service calls"),
            ("ims-dli", "IMS DL/I segment references"),
            ("data-items", "byte offsets, lengths, REDEFINES, level-88s"),
            ("program-signature", "a program's calling interface"),
            ("xref", "cross-reference listing of every symbol"),
            ("chunks", "structure-aware paragraph/section chunks with metadata"),
            ("business-rules", "decisions, validations and calculations"),
            ("lineage", "field-level data flow inside one program"),
            ("diff", "what changed in behavior between two versions"),
        ),
    ),
    (
        "Ask about a program or codebase (the MCP server's questions)",
        (
            ("slice", "the statements that can affect one field"),
            ("brief", "a one-screen summary of a program"),
            ("callers-of", "who PERFORMs a paragraph or CALLs a program"),
            ("where-from", "where a field's value comes from, across programs"),
            ("find-statements", "statements by verb, operand, text or paragraph"),
            ("change-scope", "every line, record and program a field change touches"),
            ("dataset-users", "every job, step and program using a dataset"),
            ("jobs-running", "every JCL step that runs a program"),
        ),
    ),
    (
        "Analyze a codebase",
        (
            ("codebase-graph", "CALL / LINK / XCTL and copybook graphs"),
            ("copybook-impact", "every program a copybook change reaches"),
            ("call-check", "CALL arguments vs the callee's interface"),
            ("check", "references an edit broke, here and where it reaches"),
            ("unused", "copybooks nothing COPYs, programs nothing runs"),
            ("field-impact", "where a field's value flows across programs"),
            ("reach", "which output fields a field change would change"),
            ("widen-check", "what a PICTURE change breaks"),
            ("jcl", "which program each JCL step runs, DD -> dataset"),
            ("defs", "CICS CSD, BMS maps, DB2 DDL, IMS DBD/PSB/ACBGEN as JSON"),
        ),
    ),
    (
        "Test data",
        (
            ("gen-data", "synthetic CSV rows from a copybook layout"),
            ("decode", "decode a record image / EBCDIC file via a copybook"),
            ("compare", "compare two record files field by field"),
            (
                "convert",
                "convert record data bidirectionally (record <-> csv/json/jsonl)",
            ),
            (
                "gen-schema",
                "emit JSON Schema, Avro, Protobuf, SQL DDL, or Python/Java codecs",
            ),
            ("gen-fixtures", "boundary mocks and asserts for a program"),
        ),
    ),
    (
        "Reference and integrations",
        (
            ("le-info", "signature of an LE service or intrinsic function"),
            ("ask", "run the command a plain question needs, with its output"),
            ("init", "AGENTS.md / CLAUDE.md telling agents which command to run"),
        ),
    ),
)

#: Compact 6-line routing header printed at the top of ``lu cobol analyze --help``
#: and ``lu cobol --help`` so users and agents jump straight to the right command.
ANALYZE_COMMON_QUESTIONS = """\
Most common questions:
  Forward multi-step / JCL field impact?   lu cobol analyze reach FIELD src/ --jcl jcl/ --dataset DSN
  Everything a field change touches?       lu cobol analyze change-scope FIELD --root .
  Record byte offsets & lengths?           lu cobol analyze data-items PROG.cbl
  Unreachable paragraphs / dead code?      lu cobol analyze unused --inside PROG.cbl
  CALL / LINK / copybook dependency graph? lu cobol analyze codebase-graph src/ --copybook-path copy/
  Not sure which command?                  lu ask "your question in plain English"
"""

#: The questions an agent or a person most often brings, each with the one
#: command that answers it whole. Printed first: an agent reading
#: ``--help`` decides from this block whether to run a command or read the
#: source by hand, and the 50-command list below does not say which one
#: answers its question.
QUESTIONS = """\
Which command answers your question:
  If field X of an input changes, which output fields change (step by step
  through the job, every job that reads the dataset)?
      lu cobol analyze reach X src/ --jcl jcl/ --dataset INPUT.DSN
      (or --program PGM)
  What does widening / changing field X touch: every line that refers to
  it, the records that change length, the programs to recompile?
      lu cobol analyze change-scope X --root .
  What breaks at the new size (truncation, layouts, CALLs, datasets)?
      lu cobol analyze change-scope X --to '9(11)' --root src/
  Byte offsets and lengths of every field in a record?
      lu cobol analyze data-items PROG.cbl --record RECORD-NAME
  Which paragraphs can never run?
      lu cobol analyze unused --inside PROG.cbl
  CALL / LINK / copybook dependency graph?
      lu cobol analyze codebase-graph src/ --copybook-path copy/
  Everything one job, transaction or program reaches (programs, copybooks,
  datasets, tables)?
      lu call-tree NAME        (lu entry-points lists the jobs and transactions)
  How big, complex, risky or tested is it, and what does a change to it
  reach (a program, job, copybook, dataset or COPYBOOK.FIELD)? A few lines
  from the scan database, with a stored summary: read this before the source.
      lu metrics NAME          (lu metrics alone ranks the programs by risk)
  Who CALLs / PERFORMs it?
      lu cobol analyze callers-of NAME
  Test data for the batch programs, to upload to z/OS (a file per input
  dataset: EBCDIC, fixed-length records, keys that match across files)?
      lu testdata              (its README.md says where each file goes)
  Which programs COPY a copybook?
      lu cobol analyze copybook-impact MEMBER src/
  Which steps does a job run, with which datasets (its PROCs expanded)?
      lu jcl analyze JOB.jcl --explode --proc-path proclib/
  Did my edit break a reference here or in what it reaches?
      lu cobol check edits --format text   (vs HEAD; --since origin/main in CI)
  Not sure?  lu ask "the question in plain words"   (runs the command for you)
  An empty answer from these commands is an answer: the analysis found no
  path, not "nothing was checked" (the output says why).
"""

QUICK_START = """\
Quick start:
  lu cobol parse PROG.cbl --copybook-path ./copybooks -o prog.json
  lu cobol lint src/*.cbl --format text --fail-on error
  lu cobol analyze unused --inside PROG.cbl
  lu cobol analyze copybook-impact CUSTREC src/ --copybook-path ./copybooks
  lu cobol <command> --help        every flag of one command, with examples"""

EXIT_CODES = """\
Exit codes:
  0  success (analyzer findings alone never fail a run)
  1  a gate tripped: --fail-on (lint, widen-check, call-check, check),
     jcl --strict, defs --strict; for compare, "the files differ"
  2  the command line was rejected, a file could not be read, parsed or
     written, or some input only partly parsed (output is still written;
     see stderr)"""

DEFAULTS = """\
Defaults:
  A lucille.toml (or lucille.toml) in the current directory or a parent supplies
  copybook paths, defines and per-command defaults; flags always win.
  See it with 'lu config'; skip it with --no-config."""


def overview_text() -> str:
    """The grouped command list shown by ``lu cobol --help``."""
    width = max(len(name) for _, cmds in COMMAND_GROUPS for name, _ in cmds)
    lines: list[str] = ["Commands:"]
    for title, commands in COMMAND_GROUPS:
        lines.append(f"  {title}:")
        for name, summary in commands:
            lines.append(f"    {name.ljust(width)}  {summary}")
    return "\n".join(lines)


def suggest_command(word: str, known: frozenset[str] | set[str]) -> str | None:
    """The registered command *word* is most likely a typo of, if any."""
    matches = difflib.get_close_matches(word.lower(), sorted(known), n=1, cutoff=0.6)
    return matches[0] if matches else None


class TopLevelParser(argparse.ArgumentParser):
    """``lu cobol`` itself: the subcommand list is printed grouped.

    Only the help screen changes. The subparsers action keeps every choice
    (``tools/okf_check.py`` reads them to generate the CLI table), it is
    just not printed as argparse's flat ``{parse,batch,...}`` block.
    """

    def format_help(self) -> str:
        formatter = self._get_formatter()
        formatter.add_usage(self.usage, self._actions, self._mutually_exclusive_groups)
        formatter.add_text(self.description)
        formatter.add_text(QUESTIONS)
        formatter.add_text(overview_text())
        for group in self._action_groups:
            actions = [
                a
                for a in group._group_actions
                if not isinstance(a, argparse._SubParsersAction)
            ]
            if not actions:
                continue
            formatter.start_section(group.title)
            formatter.add_arguments(actions)
            formatter.end_section()
        formatter.add_text(QUICK_START)
        formatter.add_text(EXIT_CODES)
        formatter.add_text(DEFAULTS)
        return formatter.format_help()


#: Printed under every subcommand's own help: ``--config`` / ``--no-config``
#: are declared on the top-level parser only (``main()`` takes them out of
#: argv first), so a subcommand's option list never shows them.
SUBCOMMAND_CONFIG_NOTE = """\
Project config:
  --config FILE   read lucille.toml defaults from FILE (anywhere on the line)
  --no-config     ignore any lucille.toml; flags and built-in defaults only"""


class SubcommandParser(argparse.ArgumentParser):
    """One subcommand's parser: argparse's own help, plus the config flags.

    ``add_subparsers`` makes each subparser an instance of the *top-level*
    parser's class by default, so every ``lu cobol X --help`` printed
    the whole command overview in place of X's own epilog (its examples,
    the MCP server's tool list).
    """

    def format_help(self) -> str:
        return (
            super().format_help().rstrip("\n") + "\n\n" + SUBCOMMAND_CONFIG_NOTE + "\n"
        )


#: What ``lu cobol``'s ``add_subparsers`` returns, and every
#: ``_build_*_parser`` takes.
Subparsers: TypeAlias = "argparse._SubParsersAction[SubcommandParser]"


def grouped_command_names() -> list[str]:
    """Every command named in :data:`COMMAND_GROUPS`, in display order."""
    return [name for _, commands in COMMAND_GROUPS for name, _ in commands]
