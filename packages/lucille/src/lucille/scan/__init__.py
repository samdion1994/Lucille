"""lucille.scan: one pass over a repository that records how its files connect.

``lucille scan <repo>`` discovers the COBOL programs, copybooks, JCL jobs and
PROCs under a directory, extracts the connections between them (CALL, CICS
LINK/XCTL, COPY and EXEC SQL INCLUDE, EXEC PGM, EXEC PROC, DD datasets),
resolves each target name against the scanned files and writes everything to
one SQLite database. The public surface is :mod:`lucille.scan.api`.
"""

from __future__ import annotations

from lucille import __version__
from lucille.scan.api import (
    CONNECTION_TYPES,
    RESOLUTIONS,
    Connection,
    ScannedFile,
    ScanSummary,
    main,
    scan_repository,
)

__all__ = [
    "CONNECTION_TYPES",
    "RESOLUTIONS",
    "Connection",
    "ScanSummary",
    "ScannedFile",
    "__version__",
    "main",
    "scan_repository",
]
