"""``lucille.jcl.disposition``: the one reading of a ``DISP=`` every consumer
(lineage, scan, agent tools, floorplan, job runner) shares."""

import pytest

from lucille.jcl import api
from lucille.jcl.disposition import (
    Disposition,
    disposition_role,
    effective_disposition,
    parse_disposition,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ("", "", "")),
        ("", ("", "", "")),
        ([], ("", "", "")),
        ("SHR", ("SHR", "", "")),
        ("shr", ("SHR", "", "")),
        ("(NEW,CATLG,DELETE)", ("NEW", "CATLG", "DELETE")),
        ("NEW,CATLG", ("NEW", "CATLG", "")),
        (["NEW", "CATLG", "DELETE"], ("NEW", "CATLG", "DELETE")),
        (["", "CATLG"], ("NEW", "CATLG", "")),
        ("(,CATLG,DELETE)", ("NEW", "CATLG", "DELETE")),
        ("(,,DELETE)", ("NEW", "", "DELETE")),
        ("( mod , keep )", ("MOD", "KEEP", "")),
        (" (NEW,CATLG,DELETE) ", ("NEW", "CATLG", "DELETE")),
    ],
)
def test_parse_disposition(raw, expected):
    assert parse_disposition(raw) == Disposition(*expected)


@pytest.mark.parametrize(
    ("raw", "temporary", "expected"),
    [
        (None, False, ("NEW", "DELETE", "DELETE")),
        ("NEW", False, ("NEW", "DELETE", "DELETE")),
        ("SHR", False, ("SHR", "KEEP", "KEEP")),
        ("SHR", True, ("SHR", "PASS", "PASS")),
        ("MOD", False, ("MOD", "KEEP", "KEEP")),
        (["NEW", "CATLG"], False, ("NEW", "CATLG", "CATLG")),
        ("(NEW,CATLG,DELETE)", False, ("NEW", "CATLG", "DELETE")),
        ("(,PASS)", True, ("NEW", "PASS", "PASS")),
    ],
)
def test_effective_disposition(raw, temporary, expected):
    assert effective_disposition(raw, temporary=temporary) == Disposition(*expected)


@pytest.mark.parametrize(
    ("status", "normal", "kept", "expected"),
    [
        ("NEW", "CATLG", False, "write"),
        ("MOD", "", False, "write"),
        ("SHR", "", False, "read"),
        ("OLD", "KEEP", False, "read"),
        ("OLD", "DELETE", False, "read"),
        ("MOD", "DELETE", False, "read"),
        ("NEW", "DELETE", False, None),
        ("NEW", "", False, None),
        ("NEW", "PASS", False, None),
        ("NEW", "PASS", True, "write"),
        ("", "", False, None),
    ],
)
def test_disposition_role(status, normal, kept, expected):
    assert disposition_role(status, normal, kept=kept) == expected


def test_public_names():
    assert api.parse_disposition is parse_disposition
    assert api.WRITE_STATUSES == {"NEW", "MOD"}
    assert api.READ_STATUSES == {"SHR", "OLD"}
