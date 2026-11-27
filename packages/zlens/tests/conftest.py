"""Suite-wide pytest options.

``--shard=K/N`` keeps the K-th of N disjoint slices of the collected tests,
so CI can spread one test area over several jobs. A test's slice depends
only on its node id, so every xdist worker and every run agrees on it.
"""

from __future__ import annotations

import zlib

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        default=None,
        metavar="K/N",
        help="run only the K-th of N slices of the collected tests (1-based)",
    )


def _parse_shard(value: str) -> tuple[int, int]:
    try:
        index, total = (int(part) for part in value.split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard expects K/N, got {value!r}") from None
    if not 1 <= index <= total:
        raise pytest.UsageError(f"--shard {value}: K must be between 1 and N")
    return index, total


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    value = config.getoption("--shard")
    if not value:
        return
    index, total = _parse_shard(value)
    keep: list[pytest.Item] = []
    drop: list[pytest.Item] = []
    for item in items:
        slot = zlib.crc32(item.nodeid.encode()) % total + 1
        (keep if slot == index else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = keep
