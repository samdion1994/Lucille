"""
COBOL Parser - A comprehensive COBOL parser for Python with IBM Enterprise COBOL focus.

This package provides modern Python tools for parsing, analyzing, and working with
COBOL source code, with special emphasis on IBM Enterprise COBOL dialects.

Key Features:
- A cap on how many errors one parse records (``MemoryConfiguration``)
- JSON export for cross-platform interoperability
- Enhanced error recovery modes (fail-fast vs collect-all)
- IBM Enterprise COBOL dialect priority
- Test-driven development with 90%+ code coverage

Basic Usage:
    >>> from lucille.cobol import CobolParser, MemoryConfiguration, ErrorRecoveryMode
    >>>
    >>> # Configure error handling (and the recorded-error cap)
    >>> config = MemoryConfiguration(max_error_count=100)
    >>> parser = CobolParser(
    ...     memory_config=config,
    ...     error_recovery=ErrorRecoveryMode.COLLECT_ALL
    ... )
    >>>
    >>> # Parse COBOL source
    >>> with open('program.cbl', 'r') as f:
    ...     ast = parser.parse(f.read())
    >>>
    >>> # Export to JSON for interoperability
    >>> json_output = ast.to_json()

Advanced Usage:
    >>> from lucille.cobol.plugins import DialectType, SerializationConfig
    >>>
    >>> # Use IBM Enterprise COBOL dialect with custom serialization
    >>> serialization = SerializationConfig(include_metadata=True)
    >>> parser = CobolParser(
    ...     dialect=DialectType.IBM_ENTERPRISE, serialization_config=serialization
    ... )

Memory:
    The parser never stops at a memory limit; ``MemoryConfiguration`` holds
    only ``max_error_count``. Measure real peak memory with
    ``lucille.cobol.profiling.ProfilerContext``.

Error Recovery:
    Choose between fail-fast and collect-all error recovery modes:

    >>> # Fail on first error (default)
    >>> strict_parser = CobolParser(error_recovery=ErrorRecoveryMode.FAIL_FAST)
    >>>
    >>> # Collect all errors for comprehensive reporting
    >>> lenient_parser = CobolParser(error_recovery=ErrorRecoveryMode.COLLECT_ALL)

Importing the package is cheap: every name below is loaded from its module
on first use (PEP 562), so ``from lucille.cobol.api import SOURCE_SUFFIXES``
does not pay for the parser and the analyzers
(``tests/cobol/contracts/test_lazy_import.py``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from lucille.core.lazy import lazy_exports as _lazy_exports

from ._version import __version__

if TYPE_CHECKING:
    from .analysis import (
        BranchArm,
        BranchNode,
        BusinessRule,
        BusinessRuleExtractor,
        BusinessRuleReport,
        CloneGroup,
        CloneMember,
        ComplexityAnalyzer,
        ComplexityReport,
        ComplexityThresholds,
        ComponentBreakdown,
        CRUDFlags,
        CRUDMatrix,
        CRUDMatrixGenerator,
        DataCategory,
        DclgenChecker,
        DclgenReport,
        DclgenViolation,
        DeadCodeAnalyzer,
        DeadCodeItem,
        DeadCodeReport,
        DebtWeights,
        DynamicCallAnalyzer,
        FileEntry,
        FlowEdge,
        FlowEdgeType,
        FlowNode,
        IOLogger,
        IOLogReport,
        IOOperation,
        IOSequenceAnalyzer,
        IOSequenceReport,
        IOSequenceViolation,
        IOViolationKind,
        LanguageEnvironmentAnalyzer,
        LEAnalysisResult,
        LEFunctionUsage,
        LEServiceCall,
        LinkageChecker,
        LinkageReport,
        LinkageViolation,
        LinkageViolationKind,
        LintAnalyzer,
        LintFinding,
        LintReport,
        MoveTypeChecker,
        MoveTypeReport,
        MoveTypeViolation,
        MoveViolationKind,
        OffenderProcedure,
        ProcedureComplexity,
        ProgramAnalyzer,
        ProgramContext,
        ProgramFlowAnalyzer,
        ProgramFlowReport,
        RecursionRisk,
        RecursionRiskAnalyzer,
        RecursionRiskReport,
        RedundancyAnalyzer,
        RedundancyReport,
        TableEntry,
        TechnicalDebtAnalyzer,
        TechnicalDebtReport,
        UnusedVariableAnalyzer,
        UnusedVariableItem,
        UnusedVariableReport,
    )
    from .batch import (
        BatchResult,
        parse_files,
        parse_files_with_copybooks,
    )
    from .dialects import (
        IBMEnterpriseCobol,
    )
    from .lexer import (
        CobolLexer,
        LexerError,
        Token,
        TokenType,
        tokenize_cobol,
    )
    from .models.ast_base import (
        ASTNode,
        SourceLocation,
    )
    from .models.data_items import (
        CobolDataItem,
        OccursClause,
        PictureClause,
    )
    from .models.program import (
        CobolDivision,
        CobolProgram,
        CobolSection,
    )
    from .models.statements import (
        CobolExpression,
        CobolStatement,
        CommitStatement,
        DisplayStatement,
        EvaluateStatement,
        MoveStatement,
        PerformStatement,
        RollbackStatement,
        WhenClause,
    )
    from .parser import (
        CobolParser,
        ParseResult,
        parse_cobol,
        parse_cobol_with_expansion,
    )
    from .plugins.errors import ParseError
    from .plugins.options import (
        DialectType,
        ErrorRecoveryMode,
        MemoryConfiguration,
        ParseStatistics,
        SerializationConfig,
    )
    from .portfolio import (
        ScanOptions,
        ScanReport,
        cross_file_clone_groups,
        scan_files,
    )
    from .preprocess import (
        CircularReferenceError,
        CopybookNotFoundError,
        EncodingError,
        NestingDepthError,
        PathTraversalError,
        PreprocessingError,
        normalize_fixed_format,
    )
    from .preprocess.copybook_expander import (
        clear_file_cache,
        expand_copybooks,
        get_file_cache_stats,
        set_file_cache_size,
    )
    from .preprocess.models import (
        CopybookExpansion,
        CopybookSearchPath,
        CopyStatement,
        ExpansionStatistics,
    )
    from .profiling import (
        FunctionProfile,
        ProfilingResult,
    )

    # Backward-compatible alias: the backend integration contract historically
    # referred to the canonical parse exception as ``CobolParseError``.
    CobolParseError = ParseError

__author__ = "Samuel Dion"
__license__ = "AGPL-3.0-or-later"

_LAZY: dict[str, str] = {
    "BranchArm": ".analysis",
    "BranchNode": ".analysis",
    "BusinessRule": ".analysis",
    "BusinessRuleExtractor": ".analysis",
    "BusinessRuleReport": ".analysis",
    "CloneGroup": ".analysis",
    "CloneMember": ".analysis",
    "ComplexityAnalyzer": ".analysis",
    "ComplexityReport": ".analysis",
    "ComplexityThresholds": ".analysis",
    "ComponentBreakdown": ".analysis",
    "CRUDFlags": ".analysis",
    "CRUDMatrix": ".analysis",
    "CRUDMatrixGenerator": ".analysis",
    "DataCategory": ".analysis",
    "DclgenChecker": ".analysis",
    "DclgenReport": ".analysis",
    "DclgenViolation": ".analysis",
    "DeadCodeAnalyzer": ".analysis",
    "DeadCodeItem": ".analysis",
    "DeadCodeReport": ".analysis",
    "DebtWeights": ".analysis",
    "DynamicCallAnalyzer": ".analysis",
    "FileEntry": ".analysis",
    "FlowEdge": ".analysis",
    "FlowEdgeType": ".analysis",
    "FlowNode": ".analysis",
    "IOLogger": ".analysis",
    "IOLogReport": ".analysis",
    "IOOperation": ".analysis",
    "IOSequenceAnalyzer": ".analysis",
    "IOSequenceReport": ".analysis",
    "IOSequenceViolation": ".analysis",
    "IOViolationKind": ".analysis",
    "LanguageEnvironmentAnalyzer": ".analysis",
    "LEAnalysisResult": ".analysis",
    "LEFunctionUsage": ".analysis",
    "LEServiceCall": ".analysis",
    "LinkageChecker": ".analysis",
    "LinkageReport": ".analysis",
    "LinkageViolation": ".analysis",
    "LinkageViolationKind": ".analysis",
    "LintAnalyzer": ".analysis",
    "LintFinding": ".analysis",
    "LintReport": ".analysis",
    "MoveTypeChecker": ".analysis",
    "MoveTypeReport": ".analysis",
    "MoveTypeViolation": ".analysis",
    "MoveViolationKind": ".analysis",
    "OffenderProcedure": ".analysis",
    "ProcedureComplexity": ".analysis",
    "ProgramAnalyzer": ".analysis",
    "ProgramContext": ".analysis",
    "ProgramFlowAnalyzer": ".analysis",
    "ProgramFlowReport": ".analysis",
    "RecursionRisk": ".analysis",
    "RecursionRiskAnalyzer": ".analysis",
    "RecursionRiskReport": ".analysis",
    "RedundancyAnalyzer": ".analysis",
    "RedundancyReport": ".analysis",
    "TableEntry": ".analysis",
    "TechnicalDebtAnalyzer": ".analysis",
    "TechnicalDebtReport": ".analysis",
    "UnusedVariableAnalyzer": ".analysis",
    "UnusedVariableItem": ".analysis",
    "UnusedVariableReport": ".analysis",
    "BatchResult": ".batch",
    "parse_files": ".batch",
    "parse_files_with_copybooks": ".batch",
    "IBMEnterpriseCobol": ".dialects",
    "CobolLexer": ".lexer",
    "LexerError": ".lexer",
    "Token": ".lexer",
    "TokenType": ".lexer",
    "tokenize_cobol": ".lexer",
    "ASTNode": ".models.ast_base",
    "SourceLocation": ".models.ast_base",
    "CobolDataItem": ".models.data_items",
    "OccursClause": ".models.data_items",
    "PictureClause": ".models.data_items",
    "CobolDivision": ".models.program",
    "CobolProgram": ".models.program",
    "CobolSection": ".models.program",
    "CobolExpression": ".models.statements",
    "CobolStatement": ".models.statements",
    "CommitStatement": ".models.statements",
    "DisplayStatement": ".models.statements",
    "EvaluateStatement": ".models.statements",
    "MoveStatement": ".models.statements",
    "PerformStatement": ".models.statements",
    "RollbackStatement": ".models.statements",
    "WhenClause": ".models.statements",
    "CobolParser": ".parser",
    "ParseResult": ".parser",
    "parse_cobol": ".parser",
    "parse_cobol_with_expansion": ".parser",
    "DialectType": ".plugins.options",
    "ErrorRecoveryMode": ".plugins.options",
    "MemoryConfiguration": ".plugins.options",
    "ParseError": ".plugins.errors",
    # The same class under a second spelling.
    "CobolParseError": ".plugins.errors:ParseError",
    "ParseStatistics": ".plugins.options",
    "SerializationConfig": ".plugins.options",
    "CircularReferenceError": ".preprocess",
    "CopybookNotFoundError": ".preprocess",
    "EncodingError": ".preprocess",
    "NestingDepthError": ".preprocess",
    "PathTraversalError": ".preprocess",
    "PreprocessingError": ".preprocess",
    "normalize_fixed_format": ".preprocess",
    "clear_file_cache": ".preprocess.copybook_expander",
    "expand_copybooks": ".preprocess.copybook_expander",
    "get_file_cache_stats": ".preprocess.copybook_expander",
    "set_file_cache_size": ".preprocess.copybook_expander",
    "CopybookExpansion": ".preprocess.models",
    "CopybookSearchPath": ".preprocess.models",
    "CopyStatement": ".preprocess.models",
    "ExpansionStatistics": ".preprocess.models",
    "FunctionProfile": ".profiling",
    "ProfilingResult": ".profiling",
    "ScanOptions": ".portfolio",
    "ScanReport": ".portfolio",
    "cross_file_clone_groups": ".portfolio",
    "scan_files": ".portfolio",
}

# ``submodules``: ``lucille.cobol.analysis`` and the other subpackages used to be
# bound here by the eager imports; code that reaches them as attributes without
# importing them first keeps working. Cached, so
# ``unittest.mock.patch("lucille.cobol.parse_cobol")`` restores the same object it
# replaced.
__getattr__, __dir__ = _lazy_exports(globals(), _LAZY, submodules=True)


# Public API - controls what gets imported with "from lucille.cobol import *"
__all__ = [
    # Core parsing errors and configuration
    "ParseError",
    "CobolParseError",
    "ParseStatistics",
    # AST model classes
    "CobolProgram",
    "CobolDivision",
    "CobolSection",
    "CobolStatement",
    "CobolExpression",
    "EvaluateStatement",
    "WhenClause",
    "CobolDataItem",
    "SourceLocation",
    "ASTNode",
    "MoveStatement",
    "DisplayStatement",
    "PerformStatement",
    "CommitStatement",
    "RollbackStatement",
    "PictureClause",
    "OccursClause",
    # Lexer components
    "CobolLexer",
    "Token",
    "TokenType",
    "LexerError",
    "tokenize_cobol",
    # Parser components
    "CobolParser",
    "ParseResult",
    "parse_cobol",
    # Batch parsing
    "parse_files",
    "parse_files_with_copybooks",
    "BatchResult",
    # Multi-file analyzer scan
    "scan_files",
    "ScanOptions",
    "ScanReport",
    "cross_file_clone_groups",
    # Profiling
    "ProfilingResult",
    "FunctionProfile",
    # Preprocessing utilities
    "normalize_fixed_format",
    # Enhanced features
    "MemoryConfiguration",
    "SerializationConfig",
    "ErrorRecoveryMode",
    "DialectType",
    # Package metadata
    "__version__",
    "__author__",
    "__license__",
    # Dialect support
    "IBMEnterpriseCobol",
    # Copybook expansion
    "expand_copybooks",
    "parse_cobol_with_expansion",
    "clear_file_cache",
    "set_file_cache_size",
    "get_file_cache_stats",
    "CopybookExpansion",
    "CopyStatement",
    "CopybookSearchPath",
    "ExpansionStatistics",
    "PreprocessingError",
    "CircularReferenceError",
    "CopybookNotFoundError",
    "PathTraversalError",
    "EncodingError",
    "NestingDepthError",
    # Analysis utilities
    "ProgramAnalyzer",
    "CRUDFlags",
    "CRUDMatrix",
    "CRUDMatrixGenerator",
    "DeadCodeAnalyzer",
    "DeadCodeReport",
    "DeadCodeItem",
    "DynamicCallAnalyzer",
    "FileEntry",
    "TableEntry",
    "LanguageEnvironmentAnalyzer",
    "LEAnalysisResult",
    "LEFunctionUsage",
    "LEServiceCall",
    "ProgramContext",
    "ProgramFlowAnalyzer",
    "ProgramFlowReport",
    "BranchArm",
    "BranchNode",
    "FlowNode",
    "FlowEdge",
    "FlowEdgeType",
    "IOLogger",
    "IOLogReport",
    "IOOperation",
    "UnusedVariableAnalyzer",
    "UnusedVariableReport",
    "UnusedVariableItem",
    "DclgenChecker",
    "DclgenReport",
    "DclgenViolation",
    "IOSequenceAnalyzer",
    "IOSequenceReport",
    "IOSequenceViolation",
    "IOViolationKind",
    "LinkageChecker",
    "LinkageReport",
    "LinkageViolation",
    "LinkageViolationKind",
    "MoveTypeChecker",
    "MoveTypeReport",
    "MoveTypeViolation",
    "MoveViolationKind",
    "DataCategory",
    "LintAnalyzer",
    "LintReport",
    "LintFinding",
    "RecursionRiskAnalyzer",
    "RecursionRiskReport",
    "RecursionRisk",
    "ComplexityAnalyzer",
    "ComplexityReport",
    "ComplexityThresholds",
    "ProcedureComplexity",
    "BusinessRuleExtractor",
    "BusinessRuleReport",
    "BusinessRule",
    "RedundancyAnalyzer",
    "RedundancyReport",
    "CloneGroup",
    "CloneMember",
    "TechnicalDebtAnalyzer",
    "TechnicalDebtReport",
    "DebtWeights",
    "ComponentBreakdown",
    "OffenderProcedure",
    # Will be added when implemented:
    # "ANSICobol",
    # "MicroFocusCobol",
]

# Configure default logging for the package
_logger = logging.getLogger(__name__)
_logger.addHandler(logging.NullHandler())
