"""Seeded random mutations of a real job: the parser fails only cleanly.

Each seed deletes, inserts or replaces a few characters of
``fixtures/real_world/complex_proc.jcl``. The parse either returns a job or
raises one of the documented :class:`JCLParseError` subclasses: never an
IndexError, KeyError or other crash. A failing case prints its seed and text.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from lucille.jcl import parse_jcl
from lucille.jcl.errors import JCLParseError

BASE = (
    Path(__file__).parent.parent / "fixtures/real_world/complex_proc.jcl"
).read_text()
ALPHABET = "/,()='&.* ABCXYZ019\n"
CASES_PER_SEED = 60


def _mutants(seed: int) -> list[str]:
    rng = random.Random(seed)
    mutants = []
    for _ in range(CASES_PER_SEED):
        chars = list(BASE)
        for _ in range(rng.randint(1, 6)):
            k = rng.randrange(len(chars))
            roll = rng.random()
            if roll < 0.4:
                del chars[k]
            elif roll < 0.8:
                chars.insert(k, rng.choice(ALPHABET))
            else:
                chars[k] = rng.choice(ALPHABET)
        mutants.append("".join(chars))
    return mutants


@pytest.mark.parametrize("seed", range(5))
def test_mutated_jobs_parse_or_fail_cleanly(seed: int) -> None:
    for text in _mutants(seed):
        try:
            job = parse_jcl(text)
        except JCLParseError:
            continue
        except Exception as exc:  # pragma: no cover - the failure being tested
            pytest.fail(f"seed {seed}: {type(exc).__name__}: {exc}\n{text}")
        assert job.name, (seed, text)
