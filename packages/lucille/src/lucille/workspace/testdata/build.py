"""Re-exports of :mod:`lucille.scan.api`'s test-data builder for ``lu testdata``."""

from __future__ import annotations

from lucille.cobol import api as cobol_api
from lucille.scan.api import TESTDATA_CODE_PAGE as CODE_PAGE
from lucille.scan.api import TESTDATA_INVARIANT as INVARIANT
from lucille.scan.api import MockDataError
from lucille.scan.api import TestdataResult as Result
from lucille.scan.api import TestdataTable as Table
from lucille.scan.api import build_testdata as build
from lucille.scan.api import finish_testdata as finish
from lucille.scan.api import generate_testdata_table as generate
from lucille.scan.api import link_testdata as link

#: The two ways a record is written: for z/OS, and as GnuCOBOL reads it.
EBCDIC = cobol_api.Charset.EBCDIC
ASCII = cobol_api.Charset.ASCII

__all__ = [
    "ASCII",
    "CODE_PAGE",
    "EBCDIC",
    "INVARIANT",
    "MockDataError",
    "Result",
    "Table",
    "build",
    "finish",
    "generate",
    "link",
]
