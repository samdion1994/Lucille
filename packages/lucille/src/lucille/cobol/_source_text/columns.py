"""One fixed-format line's columns: the margins, the indicator sets, and the
helpers that read them.

Columns 1-6 are the sequence area, 7 the indicator, 8-72 the code (Area A
from 8, Area B from 12) and 73-80 the identification area. Callers name the
area they want (``code_area(line)``) instead of slicing ``line[7:72]``
themselves. Each helper takes a line as written (callers expand tabs first
where they need to) and never raises on a short one: an area the line does
not reach reads empty.

A leaf: it imports nothing, so lucille mock's start-up paths can read it
through :mod:`lucille.cobol.api` without loading the preprocessor
(``tests/mock/unit/test_suffixes.py``). :mod:`.normalize` re-exports the
constants. JCL's column 72 is a different rule (continuation, not a cut);
JCL card slicing does not use these helpers.
"""

# Fixed-format margins (1-based columns)
DEFAULT_SEQ_COL_END = 6  # 1-6 sequence numbers
INDICATOR_COL = 7  # column 7 indicator position (1-based)
TEXT_START_COL = 8  # program text begins (1-based)
TEXT_END_COL = 72  # program text end (inclusive, 1-based)
AREA_B_COL = 12  # Area B begins (1-based)
IDENTIFICATION_END_COL = 80  # 73-80 identification area end (inclusive, 1-based)

# Column-7 indicator characters that mark a line as a comment. These are the
# single source of truth for every site that classifies indicator characters
# -- normalize.normalize_fixed_format, copy_statement_parser.is_comment_line,
# source_format.detect_fixed_format, and lexer._fixed_format_comment_tokens all
# derive from these sets. The next shop convention from the corpus goes here,
# not into another hand-maintained per-site tuple.
COMMENT_INDICATORS = frozenset({"*", "/"})  # unconditional: comment / page eject
DEBUG_INDICATORS = frozenset({"D", "d"})  # debug lines (flag-gated in normalize)
VERSION_TAG_INDICATORS = frozenset({"V", "v"})  # version tags (flag-gated too)
ALL_COMMENT_INDICATORS = COMMENT_INDICATORS | DEBUG_INDICATORS | VERSION_TAG_INDICATORS


def sequence_area(line: str) -> str:
    """Columns 1-6 of *line*: the sequence area."""
    return line[:DEFAULT_SEQ_COL_END]


def indicator(line: str) -> str:
    """Column 7 of *line*, or ``""`` when the line is shorter than that."""
    return line[INDICATOR_COL - 1 : INDICATOR_COL]


def code_area(line: str) -> str:
    """Columns 8-72 of *line*: Areas A and B, the program text."""
    return line[TEXT_START_COL - 1 : TEXT_END_COL]


def indicator_and_code_area(line: str) -> str:
    """Columns 7-72 of *line*: the indicator column and the code area."""
    return line[INDICATOR_COL - 1 : TEXT_END_COL]


def without_identification_area(line: str) -> str:
    """*line* cut after column 72: columns 73-80 are never read."""
    return line[:TEXT_END_COL]


def blank_sequence_area(line: str) -> str:
    """*line* with its sequence area (columns 1-6) replaced by blanks."""
    return " " * len(sequence_area(line)) + line[DEFAULT_SEQ_COL_END:]


def has_plain_sequence_area(line: str) -> bool:
    """Whether columns 1-6 of *line* are blank or a number: the two
    conventional fills, and so a line that looks fixed-format on its own."""
    area = sequence_area(line).strip()
    return not area or area.isdigit()


def is_fixed_comment_line(line: str) -> bool:
    """A ``*`` or ``/`` in column 7: a fixed-format comment line."""
    return indicator(line) in COMMENT_INDICATORS


def is_fixed_debug_line(line: str) -> bool:
    """A ``D`` or ``d`` in column 7: a fixed-format debugging line."""
    return indicator(line) in DEBUG_INDICATORS


def is_fixed_continuation_line(line: str) -> bool:
    """A ``-`` in column 7: a fixed-format continuation line."""
    return indicator(line) == "-"
