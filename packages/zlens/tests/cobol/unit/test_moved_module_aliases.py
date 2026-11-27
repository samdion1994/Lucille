"""Moved modules and names: the module aliases still resolve at their old
paths; the parse helpers removed from preprocess in 2.0.0 do not."""

from __future__ import annotations

import importlib
import warnings

import pytest

import zlens.cobol
from zlens.cobol import parser


def test_normalize_and_source_format_aliases_are_the_same_modules():
    from zlens.cobol._source_text import normalize, source_format

    assert importlib.import_module("zlens.cobol.preprocess._normalize") is normalize
    assert (
        importlib.import_module("zlens.cobol.preprocess.source_format") is source_format
    )
    from zlens.cobol.preprocess import normalize_fixed_format

    assert normalize_fixed_format is normalize.normalize_fixed_format


@pytest.mark.parametrize(
    "module,name",
    [
        ("zlens.cobol.preprocess", "parse_cobol_with_expansion"),
        ("zlens.cobol.preprocess.copybook_expander", "parse_cobol_with_expansion"),
        ("zlens.cobol.preprocess.copybook_expander", "warn_dropped_debug_lines"),
    ],
)
def test_moved_parse_helpers_are_gone_from_their_old_paths(module, name):
    # Removed in 2.0.0 (R17): only zlens.cobol.parser has them now.
    with pytest.raises(ImportError):
        exec(f"from {module} import {name}", {})
    assert callable(getattr(parser, name))


def test_new_homes_do_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        from zlens.cobol.parser import parse_cobol_with_expansion

        assert zlens.cobol.parse_cobol_with_expansion is parse_cobol_with_expansion
