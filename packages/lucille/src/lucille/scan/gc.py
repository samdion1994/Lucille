"""Turning the cyclic collector off around a scan's allocation-heavy passes.

The call-tree walk and the relation derivation both allocate millions of
short-lived objects that are acyclic (``Node``s, row tuples, frozen
``DataRelation``s), so the cyclic collector finds nothing to free and only
pays for the traversal: a third of the walk, a fifth of the derivation.
"""

from __future__ import annotations

import gc
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def no_gc() -> Iterator[None]:
    """Run the block with the cyclic collector off, restoring it after."""
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
