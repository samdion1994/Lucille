"""Splicer codegen helpers for COBOL<->Python runtime broker dispatch.

Emits fixed-format COBOL WORKING-STORAGE declarations and PROCEDURE DIVISION
dispatch blocks that speak the ``__LUCILLE_REQ__`` / ``__LUCILLE_RES__``
line-framed protocol implemented in :mod:`lucille.mock.runtime.broker`.
Supports hybrid coexistence: explicit static `.cut` ``MOCK`` directives take
precedence over brokered live dispatch.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lucille.mock.runtime.broker import REQ_PREFIX

#: Prefix for synthesized broker fields (cannot collide with user variables).
BROKER_PREFIX = "UT-BROKER-"


def broker_working_storage_lines() -> list[str]:
    """Fixed-format WORKING-STORAGE entries used by spliced broker calls."""
    return [
        "       01  UT-BROKER-SEQ           PIC 9(9) VALUE 0.",
        "       01  UT-BROKER-REQ           PIC X(4096) VALUE SPACES.",
        "       01  UT-BROKER-RES           PIC X(4096) VALUE SPACES.",
        "       01  UT-BROKER-TAG           PIC X(32) VALUE SPACES.",
        "       01  UT-BROKER-RSEQ          PIC X(16) VALUE SPACES.",
        "       01  UT-BROKER-STATUS        PIC X(32) VALUE SPACES.",
        "       01  UT-BROKER-PTR           PIC 9(5) VALUE 1.",
    ]


def _escape_cobol_lit(text: str) -> str:
    return text.replace('"', '""')


def _string_field_lines(in_fields: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for field_name in in_fields:
        upper = field_name.upper()
        lines.append(f'               "|{upper}=" DELIMITED BY SIZE')
        lines.append(f"               FUNCTION TRIM({upper}) DELIMITED BY SIZE")
    return lines


def _unstring_lines(out_fields: Sequence[str], status_field: str | None) -> list[str]:
    targets = ["UT-BROKER-TAG", "UT-BROKER-RSEQ", "UT-BROKER-STATUS"]
    targets.extend(f.upper() for f in out_fields)
    lines = ['           UNSTRING UT-BROKER-RES DELIMITED BY "|" INTO']
    for target in targets:
        lines.append(f"               {target}")
    lines.append("           END-UNSTRING")
    if status_field:
        lines.append(
            f"           MOVE FUNCTION NUMVAL(UT-BROKER-STATUS) TO {status_field.upper()}"
        )
    return lines


def broker_dispatch_lines(
    category: str,
    key: str,
    *,
    in_fields: Sequence[str] = (),
    out_fields: Sequence[str] = (),
    status_field: str | None = None,
) -> list[str]:
    """Emit fixed-format COBOL lines that send one broker request and unpack
    the response into *status_field* and *out_fields*."""
    cat_lit = _escape_cobol_lit(category.upper())
    key_lit = _escape_cobol_lit(key)
    lines = [
        "           ADD 1 TO UT-BROKER-SEQ",
        "           MOVE SPACES TO UT-BROKER-REQ",
        "           MOVE 1 TO UT-BROKER-PTR",
        "           STRING",
        f'               "{REQ_PREFIX}" DELIMITED BY SIZE',
        "               UT-BROKER-SEQ DELIMITED BY SIZE",
        f'               "|{cat_lit}|{key_lit}" DELIMITED BY SIZE',
        *_string_field_lines(in_fields),
        "               INTO UT-BROKER-REQ WITH POINTER UT-BROKER-PTR",
        "           END-STRING",
        "           DISPLAY FUNCTION TRIM(UT-BROKER-REQ TRAILING)",
        "           MOVE SPACES TO UT-BROKER-RES",
        "           ACCEPT UT-BROKER-RES",
        *_unstring_lines(out_fields, status_field),
    ]
    return lines


def _directive_key_pairs(directives: Sequence[Any]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for directive in directives:
        cat = str(getattr(directive, "category", "") or "").upper()
        if hasattr(getattr(directive, "category", None), "value"):
            cat = str(directive.category.value).upper()
        key = str(getattr(directive, "key", "") or "").upper()
        if cat and key:
            pairs.add((cat, key))
    return pairs


def hybrid_broker_sites(
    sites: Sequence[Any], directives: Sequence[Any]
) -> tuple[list[Any], list[Any]]:
    """Partition boundary *sites* into ``(static_mocked, brokered)``.

    Explicit static ``MOCK`` directives in *directives* always take precedence
    over live broker dispatch so a test case can override one statement while
    running the rest against the broker.
    """
    static_keys = _directive_key_pairs(directives)
    static_sites: list[Any] = []
    broker_sites: list[Any] = []
    for site in sites:
        cat_obj = getattr(site, "category", "")
        cat = str(cat_obj.value if hasattr(cat_obj, "value") else cat_obj).upper()
        keys = [str(k).upper() for k in (getattr(site, "keys", None) or ())]
        if any((cat, k) in static_keys for k in keys):
            static_sites.append(site)
        else:
            broker_sites.append(site)
    return static_sites, broker_sites
