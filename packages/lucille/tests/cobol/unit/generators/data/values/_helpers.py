"""Helpers shared by the generated value tests."""

from __future__ import annotations

import random

from lucille.cobol.layout.fields import (
    FieldCategory,
    FieldSpec,
)
from lucille.cobol.layout.options import DataGeneratorOptions
from lucille.cobol.layout.values import ValueFactory


def _spec(
    name: str,
    *,
    category: FieldCategory = FieldCategory.ALPHANUMERIC,
    size: int = 10,
    integer_digits: int = 0,
    decimal_digits: int = 0,
    is_signed: bool = False,
    value_clause: str | None = None,
) -> FieldSpec:
    return FieldSpec(
        name=name,
        path=(name,),
        column=name,
        level=5,
        picture=None,
        usage="DISPLAY",
        category=category,
        size=size,
        integer_digits=integer_digits,
        decimal_digits=decimal_digits,
        is_signed=is_signed,
        value_clause=value_clause,
    )


def _factory(seed: int = 1, **opts) -> ValueFactory:
    return ValueFactory(random.Random(seed), DataGeneratorOptions(**opts))


COPYBOOK = (
    "       01  R.\n"
    "           05  HDR VALUE 'HDR0001'.\n"
    "               10 H-TYPE PIC X(3).\n"
    "               10 H-SEQ  PIC 9(4).\n"
    "           05  BODY PIC X(3).\n"
    "           05  NUMS VALUE ZEROES.\n"
    "               10 N1 PIC 9(2).\n"
    "               10 N2 PIC 9(2).\n"
    "           05  TRL VALUE 'AB'.\n"
    "               10 T1 PIC X(1).\n"
    "               10 T2 PIC X(3).\n"
    "           05  HX VALUE X'C1C2'.\n"
    "               10 X1 PIC X(1).\n"
    "               10 X2 PIC X(1).\n"
    "           05  PK VALUE ZERO.\n"
    "               10 P1 PIC S9(3) COMP-3.\n"
)
