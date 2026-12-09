"""
Statement Parsers - Individual parsers for COBOL statement types.

This package contains all statement-specific parsers, organized and
registered through the StatementParserRegistry for dynamic dispatch.

Statement parsers are extracted from procedure division parsing to:
- Reduce parser.py line count and complexity
- Support extensible statement type recognition
- Enable custom statement parser registration
- Implement SOLID principles (Single Responsibility)

Each statement parser implements the IStatementParser interface from
lucille.cobol.frontend.interfaces.

Parsers can be registered with the StatementParserRegistry using keyword
patterns for matching statement starts.

Example:
    from lucille.cobol.frontend.registry import StatementParserRegistry
    from lucille.cobol.parsers.statements.display_parser import DisplayStatementParser

    registry = StatementParserRegistry()
    registry.register(DisplayStatementParser())
    parser = registry.find_parser(token_stream)  # Finds matching parser
"""

from .accept_parser import AcceptStatementParser
from .allocate_free_parsers import AllocateStatementParser, FreeStatementParser
from .arithmetic_parsers import (
    AddStatementParser,
    ComputeStatementParser,
    DivideStatementParser,
    MultiplyStatementParser,
    SubtractStatementParser,
)
from .call_parser import CallStatementParser
from .close_parser import CloseStatementParser
from .communication_parsers import (
    DisableStatementParser,
    EnableStatementParser,
    PurgeStatementParser,
    ReceiveStatementParser,
    SendStatementParser,
)
from .delete_parser import DeleteStatementParser
from .display_parser import DisplayStatementParser
from .entry_parser import EntryStatementParser
from .evaluate_parser import EvaluateStatementParser
from .exception_parsers import (
    RaiseStatementParser,
    ResumeStatementParser,
    ValidateStatementParser,
)
from .go_parser import GoStatementParser
from .ibm_exec_statements import (
    ExecCicsStatementParser,
    ExecImsStatementParser,
    ExecSqlStatementParser,
)
from .if_parser import IfStatementParser
from .initialize_inspect_parsers import (
    InitializeStatementParser,
    InspectStatementParser,
)
from .invoke_parser import InvokeStatementParser
from .legacy_verb_parsers import (
    ChainStatementParser,
    EnterStatementParser,
    ExamineStatementParser,
    OnStatementParser,
    ExhibitStatementParser,
    NoteStatementParser,
    ServiceStatementParser,
    TitleStatementParser,
    TraceStatementParser,
    TransformStatementParser,
)
from .move_parser import MoveStatementParser
from .open_parser import OpenStatementParser
from .perform_parser import PerformStatementParser
from .read_parser import ReadStatementParser
from .report_writer_parsers import (
    InitiateStatementParser,
    SuppressStatementParser,
    TerminateStatementParser,
)
from .rewrite_parser import RewriteStatementParser
from .search_parser import SearchStatementParser
from .set_parser import SetStatementParser
from .simple_statement_parsers import (
    AlterStatementParser,
    CancelStatementParser,
    CommitStatementParser,
    ContinueStatementParser,
    EjectStatementParser,
    ExitStatementParser,
    GenerateStatementParser,
    GobackStatementParser,
    NextSentenceStatementParser,
    ReleaseStatementParser,
    ReturnStatementParser,
    RollbackStatementParser,
    SkipStatementParser,
    UseStatementParser,
)
from .sort_merge_parsers import MergeStatementParser, SortStatementParser
from .start_parser import StartStatementParser
from .string_unstring_parsers import (
    StringStatementParser,
    UnstringStatementParser,
)
from .unlock_parser import UnlockStatementParser
from .xml_json_parser import XmlJsonStatementParser

__all__ = [
    "DisplayStatementParser",
    "MoveStatementParser",
    "IfStatementParser",
    "PerformStatementParser",
    "EvaluateStatementParser",
    "CallStatementParser",
    "AddStatementParser",
    "SubtractStatementParser",
    "MultiplyStatementParser",
    "DivideStatementParser",
    "ComputeStatementParser",
    "ExecSqlStatementParser",
    "ExecCicsStatementParser",
    "ExecImsStatementParser",
    "EntryStatementParser",
    "GoStatementParser",
    "ReadStatementParser",
    "OpenStatementParser",
    "CloseStatementParser",
    "RewriteStatementParser",
    "DeleteStatementParser",
    "StartStatementParser",
    # New parsers
    "AcceptStatementParser",
    "ContinueStatementParser",
    "NextSentenceStatementParser",
    "EjectStatementParser",
    "SkipStatementParser",
    "ExitStatementParser",
    "GobackStatementParser",
    "CancelStatementParser",
    "AlterStatementParser",
    "GenerateStatementParser",
    "ReleaseStatementParser",
    "ReturnStatementParser",
    "UseStatementParser",
    "SearchStatementParser",
    "StringStatementParser",
    "UnstringStatementParser",
    "InitializeStatementParser",
    "InspectStatementParser",
    "SetStatementParser",
    "SortStatementParser",
    "XmlJsonStatementParser",
    "MergeStatementParser",
    "UnlockStatementParser",
    "CommitStatementParser",
    "RollbackStatementParser",
    "InvokeStatementParser",
    "AllocateStatementParser",
    "FreeStatementParser",
    # Report Writer
    "InitiateStatementParser",
    "TerminateStatementParser",
    "SuppressStatementParser",
    # Communication Module
    "SendStatementParser",
    "ReceiveStatementParser",
    "EnableStatementParser",
    "DisableStatementParser",
    "PurgeStatementParser",
    # Legacy / compiler-directing
    "ExhibitStatementParser",
    "ExamineStatementParser",
    "OnStatementParser",
    "TransformStatementParser",
    "EnterStatementParser",
    "NoteStatementParser",
    "ChainStatementParser",
    "TraceStatementParser",
    "ServiceStatementParser",
    "TitleStatementParser",
    # COBOL 2002
    "RaiseStatementParser",
    "ResumeStatementParser",
    "ValidateStatementParser",
]
