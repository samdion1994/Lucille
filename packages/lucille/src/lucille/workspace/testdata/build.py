"""Re-exports of :mod:`lucille.scan.api`'s test-data builder for ``lu testdata``."""

from __future__ import annotations

from lucille.scan.api import TESTDATA_CODE_PAGE as CODE_PAGE
from lucille.scan.api import TESTDATA_INVARIANT as INVARIANT
from lucille.scan.api import MockDataError
from lucille.scan.api import TestdataResult as Result
from lucille.scan.api import TestdataTable as Table
from lucille.scan.api import build_testdata as build
from lucille.scan.api import finish_testdata as finish
from lucille.scan.api import generate_testdata_table as generate
from lucille.scan.api import link_testdata as link

__all__ = [
    "CODE_PAGE",
    "INVARIANT",
    "MockDataError",
    "Result",
    "Table",
    "build",
    "finish",
    "generate",
    "link",
]
