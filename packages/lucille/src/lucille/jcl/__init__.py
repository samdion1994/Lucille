"""
JCL Parser for Python 3.10+

A Python package for parsing IBM JCL (Job Control Language) scripts.
Provides a simple API for extracting, analyzing, and manipulating JCL statements.

The public API lives in :mod:`lucille.jcl.api`; this package re-exports all of
it. Every other module of the package is internal, except the legacy names
``lucille.jcl.parser`` keeps re-exporting for downstream code
(``tests/jcl/unit/test_parser_reexports.py``).

Logging
-------
This library emits diagnostics via the standard :mod:`logging` module under the
``lucille.jcl`` logger. Following library convention, a :class:`logging.NullHandler`
is attached so applications that do not configure logging see no output. To see
diagnostics (e.g. why an external PROC failed to load), configure logging in the
application, for example::

    import logging
    logging.getLogger("lucille.jcl").setLevel(logging.DEBUG)
    logging.basicConfig()
"""

import logging as _logging

from . import api as _api
from .api import *  # noqa: F403

__author__ = "JCL Parser Team"
__description__ = "Parse IBM JCL scripts into Python objects"

# Attach a NullHandler to the package logger so library logging is silent by
# default unless the consuming application configures handlers.
_logging.getLogger(__name__).addHandler(_logging.NullHandler())

__all__: list[str] = []
__all__ += _api.__all__
