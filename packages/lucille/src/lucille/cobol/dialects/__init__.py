"""COBOL dialect support package.

This package provides implementations of COBOL compiler dialects:
- IBM Enterprise COBOL (z/OS): ``IBMEnterpriseDialect`` / ``IBMEnterpriseCobol``
- ANSI COBOL (COBOL-85 / 2002): ``AnsiCobolDialect``
- Micro Focus COBOL: ``MicroFocusDialect``
- GnuCOBOL: ``GnuCobolDialect``
"""

from .ansi_cobol import ANSI_COBOL_DIALECT, AnsiCobolDialect
from .base import CobolDialect, DialectDiagnostic, get_dialect, register_dialect
from .gnu_cobol import GNU_COBOL_DIALECT, GnuCobolDialect
from .ibm_enterprise import (
    IBM_ENTERPRISE_DIALECT,
    IBMEnterpriseCobol,
    IBMEnterpriseDialect,
)
from .micro_focus import MICRO_FOCUS_DIALECT, MicroFocusDialect

__all__ = [
    "ANSI_COBOL_DIALECT",
    "AnsiCobolDialect",
    "CobolDialect",
    "DialectDiagnostic",
    "GNU_COBOL_DIALECT",
    "GnuCobolDialect",
    "IBM_ENTERPRISE_DIALECT",
    "IBMEnterpriseCobol",
    "IBMEnterpriseDialect",
    "MICRO_FOCUS_DIALECT",
    "MicroFocusDialect",
    "get_dialect",
    "register_dialect",
]
