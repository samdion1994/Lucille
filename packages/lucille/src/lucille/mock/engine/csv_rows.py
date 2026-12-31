"""`FROM CSV "<path>"` rows: read a CSV file into a `MOCK ... ROWS` block.

A ROWS block's inline rows are COBOL text (`( CUST-NAME = "SMITH" )`). A
CSV file holds plain data instead, the way a spreadsheet or a table export
does: its header row names the fields, and each later row is one ROWS row
(design/mock/2026-07-31-csv-sourced-rows-design.md).

```
MOCK SQL "FETCH C1" ROWS
    FROM CSV "data/customers.csv"
END-MOCK
```
```
CUST-ID,CUST-NAME,CUST-BAL
1001,SMITH,100.00
1002,"O'BRIEN, JR.",-250.50
```

The parser cannot type a cell: `parse_cut` sees `.cut` text only (`collect`
parses a suite with no program at all). So it records where each `FROM CSV`
line sits (`MockDirective.csv_rows`), and `resolve_csv_rows`, called by the
static checks once the program is parsed, reads the file and writes each
cell as the COBOL value its field's PICTURE needs:

| field | cell | value |
|---|---|---|
| alphanumeric (X, A, N, a group; N and G are measured in characters) | `SMITH` | `"SMITH"` (a `"` doubled) |
| alphanumeric | empty | `SPACES` |
| numeric | `-250.50` | `-250.50` |
| numeric | empty | `0` |
| numeric-edited | `12.5` | `12.5` (a non-number is quoted) |
| level-88 | `TRUE` / `FALSE` | `TRUE` / `FALSE` (a SET) |
| COMP-1 / COMP-2 (no PICTURE) | `1.5E3` | `1500` (any number; empty is `0`) |
| any | `SPACES`, `ZEROS`, `HIGH-VALUES`, `LOW-VALUES` | as is |

The result is ordinary rows, so everything after the checks (refusal gate,
injector, generator) sees an inline ROWS block. What a MOVE would silently
corrupt is refused instead (`CSV_ROWS_INVALID`): text longer than its
field (cut on the right), a number with more integer or decimal digits
than the PICTURE holds (cut on the left, or rounded away), a negative
number into an unsigned field (sign dropped; a numeric-edited PICTURE is
unsigned without a `+`, `-`, `CR` or `DB`), a `NULL` cell (a table
export's missing value, not COBOL's pointer figurative), a field the program does not
declare or declares ambiguously, and a row whose cell count differs from
the header's.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lucille.mock._decimal import decimal_point_is_comma, localize_numeric
from lucille.mock._qualified import qualified_member
from lucille.mock.dsl.call_arguments import _FIGURATIVES
from lucille.mock.dsl.pictures import _PICTURE_REPEAT_RE

if TYPE_CHECKING:
    from lucille.mock.model import MockDirective, MockTestSuite

logger = logging.getLogger(__name__)

CODE = "CSV_ROWS_INVALID"


#: Fields a ROWS block commonly sets that the program's own DATA DIVISION
#: may not declare at check time (a special register, the SQLCA an EXEC
#: SQL INCLUDE brings in later, the EIB / DIB lu mock synthesizes).
_SPECIAL_PICTURES = {
    "RETURN-CODE": "S9(9)",
    "SQLCODE": "S9(9)",
    "SQLSTATE": "X(5)",
    "EIBRESP": "S9(8)",
    "EIBRESP2": "S9(8)",
    "DIBSTAT": "X(2)",
}

_FIELD_RE = re.compile(r"^(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9-]*$")
_NUMBER_RE = re.compile(r"^(?P<sign>[+-]?)(?P<int>\d*)(?:\.(?P<frac>\d*))?$")
#: C0/C1 controls, DEL and the Unicode line separators: none can sit raw in
#: a COBOL literal (a newline ends it, and cobc rejects the splice).
_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


#: The floating-point usages, which take no PICTURE, by the name a
#: message gives them.
_FLOAT_USAGES = {
    "COMP-1": "COMP-1",
    "COMPUTATIONAL-1": "COMP-1",
    "FLOAT-SHORT": "COMP-1",
    "COMP-2": "COMP-2",
    "COMPUTATIONAL-2": "COMP-2",
    "FLOAT-LONG": "COMP-2",
}
#: The most digits a COBOL numeric literal may hold.
_MAX_LITERAL_DIGITS = 31


#: COBOL's pointer figurative, and what a table export writes for a
#: missing value: never what a CSV cell means.
_NULL_WORDS = frozenset({"NULL", "NULLS"})


class CsvRowsError(ValueError):
    """One problem with one `FROM CSV` line, already worded for the user."""


@dataclass(frozen=True)
class _Picture:
    kind: str  # "alpha", "numeric", "edited", "unchecked"
    length: int = 0  # alpha: positions
    integer: int = 0  # numeric: digits before the implied point
    scale: int = 0  # numeric: digits after it
    signed: bool = False  # numeric: S; edited: a +, -, CR or DB symbol
    national: bool = False  # alpha: PIC N / G, one character per position


def _shape(picture: str, decimal_comma: bool = False) -> _Picture:
    expanded = _PICTURE_REPEAT_RE.sub(
        lambda m: m.group(1) * int(m.group(2)), picture.upper()
    )
    if set(expanded) & {"X", "A"}:
        return _Picture("alpha", length=len(expanded))
    if set(expanded) & {"N", "G"}:
        return _Picture("alpha", length=len(expanded), national=True)
    signed = expanded.startswith("S")
    body = expanded[1:] if signed else expanded
    if body and not set(body) - {"9", "V"} and body.count("V") <= 1:
        integer, _, fraction = body.partition("V")
        return _Picture(
            "numeric", integer=len(integer), scale=len(fraction), signed=signed
        )
    if "P" in body and not set(body) - {"9", "V", "P"}:
        return _Picture("unchecked")
    return _edited_shape(expanded, decimal_comma=decimal_comma)


def _edited_shape(expanded: str, decimal_comma: bool = False) -> _Picture:
    """A numeric-edited PICTURE's digit capacity: its 9, Z and * positions,
    plus a floating `+`, `-` or `$` string's positions but one, split at the
    decimal point (`.` or `V`, or `,` / `V` under `DECIMAL-POINT IS COMMA`)."""
    decimal_chars = ",V" if decimal_comma else ".V"
    point = next(
        (i for i, c in enumerate(expanded) if c in decimal_chars), len(expanded)
    )

    def digits(part: str) -> int:
        count = sum(1 for c in part if c in "9Z*")
        for sign in "+-$":
            floating = part.count(sign)
            if floating > 1:
                count += floating - 1
        return count

    return _Picture(
        "edited",
        length=len(expanded),
        integer=digits(expanded[:point]),
        scale=digits(expanded[point + 1 :]),
        signed=bool(set(expanded) & {"+", "-"}) or "CR" in expanded or "DB" in expanded,
    )


def _quoted(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _float_value(field: str, text: str, usage: str, decimal_comma: bool = False) -> str:
    """A COMP-1 / COMP-2 cell: any number (an exponent form such as `1.5E3`
    too) written as a plain decimal literal; empty is 0. A float holds no
    fixed digit count, so no capacity is checked."""
    if not text:
        return "0"
    try:
        number = Decimal(text)
    except InvalidOperation:
        number = None
    if number is None or not number.is_finite():
        raise CsvRowsError(
            f"{field} is floating-point ({usage}), but {text!r} is not a number"
        )
    literal = format(number, "f")
    if "." in literal:
        literal = literal.rstrip("0").rstrip(".")
    if literal in ("-0", ""):
        literal = "0"
    if sum(c.isdigit() for c in literal) > _MAX_LITERAL_DIGITS:
        raise CsvRowsError(
            f"{text} has more digits than a COBOL numeric literal holds "
            f"({_MAX_LITERAL_DIGITS})"
        )
    return localize_numeric(literal, decimal_comma)


def _check_capacity(
    field: str, text: str, number: re.Match[str], shape: _Picture, picture: str
) -> None:
    """Refuse a number a MOVE into `picture` would cut or strip of its sign."""
    integer = number.group("int").lstrip("0")
    fraction = (number.group("frac") or "").rstrip("0")
    if len(integer) > shape.integer:
        raise CsvRowsError(
            f"{text} has {len(integer)} integer digit(s), but {field} is PIC "
            f"{picture} ({shape.integer}): a MOVE would drop the leading ones"
        )
    if len(fraction) > shape.scale:
        raise CsvRowsError(
            f"{text} has {len(fraction)} decimal digit(s), but {field} is PIC "
            f"{picture} ({shape.scale}): a MOVE would drop the last ones"
        )
    if number.group("sign") == "-" and not shape.signed and (integer or fraction):
        raise CsvRowsError(
            f"{text} is negative, but {field} is PIC {picture}, unsigned: a "
            "MOVE would store it without its sign"
        )


def float_fields(program: Any) -> dict[str, str]:
    """Name (uppercased) -> `COMP-1` / `COMP-2` for each elementary item
    declared with a floating-point usage and no PICTURE (`field_pictures`
    has no entry for it). A name also declared another way is left out."""
    if program is None:
        return {}
    from lucille.cobol.api import compute_program_data_items

    try:
        items = compute_program_data_items(program).get("items", [])
    except Exception:  # pragma: no cover - never break a run over this
        logger.debug("cannot list the program's data items", exc_info=True)
        return {}
    seen: dict[str, set[str | None]] = {}
    for item in items:
        name = str(item.get("name") or "").upper()
        if not name or name == "FILLER" or item.get("level") == 88:
            continue
        usage = None
        if not item.get("picture") and not item.get("is_group"):
            usage = _FLOAT_USAGES.get(str(item.get("usage") or "").upper())
        seen.setdefault(name, set()).add(usage)
    return {
        name: usage
        for name, usages in seen.items()
        if len(usages) == 1 and (usage := next(iter(usages))) is not None
    }


def _alpha_cobol_value(field: str, cell: str, picture: str, shape: _Picture) -> str:
    if not cell:
        return "SPACES"
    # A PIC X position is a byte, and the literal is UTF-8 in the source;
    # a PIC N / G position holds one character.
    size = len(cell) if shape.national else len(cell.encode("utf-8"))
    unit = "characters" if shape.national else "bytes"
    if size > shape.length:
        raise CsvRowsError(
            f"{cell!r} is {size} {unit}, but {field} is PIC "
            f"{picture} ({shape.length}): a MOVE would cut it short"
        )
    return _quoted(cell)


def _numeric_cobol_value(
    field: str,
    cell: str,
    text: str,
    picture: str,
    shape: _Picture,
    decimal_comma: bool,
) -> str:
    if not text:
        return "0"
    number = _NUMBER_RE.match(text)
    if number is None or not (number.group("int") or number.group("frac")):
        if shape.kind == "edited":
            if len(text.encode("utf-8")) > shape.length:
                raise CsvRowsError(
                    f"{cell!r} is longer than {field}'s PIC {picture}: a MOVE "
                    "would cut it short"
                )
            return _quoted(text)
        raise CsvRowsError(
            f"{field} is numeric (PIC {picture}), but {cell!r} is not a number"
        )
    if shape.kind in ("numeric", "edited"):
        _check_capacity(field, text, number, shape, picture)
    sign = "-" if number.group("sign") == "-" else ""
    digits = number.group("int") or "0"
    if number.group("frac"):
        digits += "." + number.group("frac")
    return localize_numeric(sign + digits, decimal_comma)


def cobol_value(
    field: str,
    cell: str,
    picture: str | None,
    condition: bool,
    float_usage: str | None = None,
    decimal_comma: bool = False,
) -> str:
    """The COBOL value a ROWS row sets `field` to for CSV cell `cell`;
    raises CsvRowsError for a cell the field cannot hold as written.
    `float_usage` (`COMP-1` / `COMP-2`) types a field with no PICTURE."""
    text = cell.strip()
    if text.upper() in _NULL_WORDS:
        # A table export's missing value, not COBOL's pointer figurative.
        raise CsvRowsError(
            f"{field}'s cell is {text!r}: a CSV cell cannot be NULL -- leave it "
            "empty for SPACES or 0, or write the value the field should hold"
        )
    if text.upper() in _FIGURATIVES:
        return text.upper()
    if condition:
        if text.upper() in ("TRUE", "FALSE"):
            return text.upper()
        raise CsvRowsError(
            f"{field} is a level-88 condition-name: its cell must be TRUE or "
            f"FALSE, not {cell!r}"
        )
    if picture is None and float_usage is not None:
        return _float_value(field, text, float_usage, decimal_comma=decimal_comma)
    if picture is None:
        raise CsvRowsError(
            f"the program declares no field {field} (or declares it more than "
            "once with different PICTUREs) -- a CSV header names the "
            "elementary items the rows set"
        )
    if _CONTROL_RE.search(cell):
        raise CsvRowsError(
            f"{cell!r} holds a line break or another control character, which "
            "a COBOL literal cannot hold"
        )
    shape = _shape(picture, decimal_comma=decimal_comma)
    if shape.kind == "alpha":
        return _alpha_cobol_value(field, cell, picture, shape)
    return _numeric_cobol_value(field, cell, text, picture, shape, decimal_comma)


def _parse_csv_records(
    path: Path, text: str, header_row: bool
) -> tuple[list[str] | None, list[tuple[int, list[str]]]]:
    reader = csv.reader(io.StringIO(text, newline=""))
    rows: list[tuple[int, list[str]]] = []
    header: list[str] | None = None if header_row else []
    try:
        for cells in reader:
            # Only a blank line is no row: `,,` is a row of empty cells
            # (SPACES / 0), which a data row may well mean.
            if not cells:
                continue
            if header is None:
                if all(not cell.strip() for cell in cells):
                    continue
                header = [cell.strip().upper() for cell in cells]
                continue
            rows.append((reader.line_num, cells))
    except csv.Error as exc:
        raise CsvRowsError(f"{path} line {reader.line_num}: {exc}") from None
    return header, rows


def _validate_csv_header(
    path: Path, header: list[str] | None, rows: list[tuple[int, list[str]]]
) -> list[str]:
    if header is None:
        raise CsvRowsError(f"{path} is empty -- its first row names the fields")
    for name in header:
        if not _FIELD_RE.match(name):
            raise CsvRowsError(
                f"{path}: header cell {name!r} is not a COBOL data-name -- the "
                "first row names the fields each column sets"
            )
    if len(set(header)) != len(header):
        raise CsvRowsError(f"{path}: the header names a field twice")
    if not rows:
        raise CsvRowsError(f"{path} has a header but no rows")
    return header


def read_csv_rows(
    path: Path, header_row: bool = True
) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """(header, [(file line, cells), ...]) of a CSV file; blank lines are
    skipped. Without `header_row` every line is a row and the header comes
    back empty. Raises CsvRowsError for a file that cannot be used."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise CsvRowsError(f"{path} does not exist") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise CsvRowsError(f"{path} cannot be read as UTF-8 text ({exc})") from None
    header, rows = _parse_csv_records(path, text, header_row)
    if not header_row:
        if not rows:
            raise CsvRowsError(f"{path} has no rows")
        return [], rows
    return _validate_csv_header(path, header, rows), rows


def record_fields(
    program: Any, file_name: str, pictures: dict[str, str]
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """The elementary fields of `file_name`'s record, in declaration order,
    their PICTUREs, and the floating-point usage of those with none
    (`COMP-1` / `COMP-2`): what a `BY POSITION` CSV's columns are. A FILLER
    holds no value a row can set and is no column. Refused: a file with no
    record or several (which layout the dump has is not known), a record
    with a table or a REDEFINES (no flat column list), and a field whose
    name the program declares again elsewhere (a row could not name it)."""
    from lucille.cobol.api import flatten_record

    data = program.get_division("DATA") if program is not None else None
    records = [
        item
        for section in (getattr(data, "sections", None) or [])
        for item in getattr(section, "children", [])
        if getattr(item, "level", None) == 1
        and str(
            (getattr(item, "_metadata", None) or {}).get("fd_file_name") or ""
        ).upper()
        == file_name.upper()
    ]
    if len(records) != 1:
        raise CsvRowsError(
            f"BY POSITION needs {file_name} to have one record layout, it has "
            f"{len(records)} -- give the CSV a header row naming the fields"
        )
    record = records[0]

    def shaped(item: Any) -> bool:
        return bool(
            getattr(item, "occurs_clause", None)
            or getattr(item, "redefines", None)
            or any(shaped(child) for child in getattr(item, "children", []) or [])
        )

    if shaped(record):
        raise CsvRowsError(
            f"BY POSITION cannot lay {record.name}'s fields out as columns: it "
            "holds a table (OCCURS) or a REDEFINES -- give the CSV a header row"
        )
    from lucille.cobol.api import compute_program_data_items

    declared: dict[str, int] = {}
    for item in compute_program_data_items(program).get("items", []):
        item_name = str(item.get("name") or "").upper()
        if item_name and item.get("level") != 88:
            declared[item_name] = declared.get(item_name, 0) + 1
    names: list[str] = []
    record_pictures: dict[str, str] = {}
    record_floats: dict[str, str] = {}
    for spec in flatten_record(record):
        name = str(spec.name).upper()
        if name == "FILLER" or not name:
            continue
        if declared.get(name, 0) > 1:
            # Declared twice (here, or here and elsewhere): `field_pictures`
            # keeps no plain key for such a name, and a row cannot name it.
            raise CsvRowsError(
                f"BY POSITION: {name} in {record.name} is declared more than "
                "once in the program, so a row cannot name it -- give the CSV a "
                "header row instead"
            )
        names.append(name)
        float_usage = _FLOAT_USAGES.get(str(spec.usage or "").upper())
        if spec.picture:
            record_pictures[name] = str(spec.picture)
        elif float_usage is not None:
            record_floats[name] = float_usage
        else:
            record_pictures[name] = ""
    if not names:
        raise CsvRowsError(f"BY POSITION: {record.name} has no named field")
    return names, record_pictures, record_floats


def _directive_rows(
    directive: MockDirective,
    base: Path,
    pictures: dict[str, str],
    conditions: set[str],
    program: Any = None,
    floats: dict[str, str] | None = None,
    decimal_comma: bool = False,
) -> None:
    """Read each of `directive.csv_rows` into `directive.rows` in place."""
    from lucille.core.paths import is_within_directory

    # Last line first, so earlier insertions never shift a later position;
    # two CSV lines at one position then still land in written order.
    for source in reversed(directive.csv_rows):
        folder = Path(source.base) if source.base else base
        anchor = folder.resolve()
        cut = f"{folder}/ profile .cut" if source.base else ".cut"
        where = f"{cut} line {source.line}: MOCK {directive.describe()}: FROM CSV {source.path!r}"
        try:
            candidate = folder / source.path
            if Path(source.path).is_absolute() or not is_within_directory(
                candidate, anchor
            ):
                raise CsvRowsError(f"path escapes test directory {anchor}")
            header, rows = read_csv_rows(candidate, not source.positional)
            field_pictures = pictures
            field_floats = floats or {}
            if source.positional:
                header, record_pictures, record_floats = record_fields(
                    program, directive.file_key, pictures
                )
                field_pictures = {**pictures, **record_pictures}
                field_floats = {**field_floats, **record_floats}
            typed: list[list[tuple[str, str]]] = []
            for file_line, cells in rows:
                if len(cells) != len(header):
                    raise CsvRowsError(
                        f"line {file_line} has {len(cells)} cell(s), the "
                        + (
                            f"record {len(header)} field(s) ({', '.join(header)})"
                            if source.positional
                            else f"header {len(header)}"
                        )
                    )
                try:
                    typed.append(
                        [
                            (
                                name,
                                cobol_value(
                                    name,
                                    cell,
                                    field_pictures.get(
                                        name, _SPECIAL_PICTURES.get(name)
                                    ),
                                    qualified_member(name, conditions),
                                    field_floats.get(name),
                                    decimal_comma=decimal_comma,
                                ),
                            )
                            for name, cell in zip(header, cells, strict=True)
                        ]
                    )
                except CsvRowsError as exc:
                    raise CsvRowsError(f"line {file_line}: {exc}") from None
        except CsvRowsError as exc:
            raise CsvRowsError(f"{where}: {exc}") from None
        assert directive.rows is not None  # the parser only allows it in ROWS
        directive.rows[source.position : source.position] = typed
        directive.row_lines[source.position : source.position] = [source.line] * len(
            typed
        )
    directive.csv_rows = []


def resolve_csv_rows(
    suite: MockTestSuite,
    cut_dir: Path,
    program: Any,
    decimal_comma: bool | None = None,
) -> list[str]:
    """Read every `FROM CSV` line of `suite` into its directive's rows,
    typed against `program`'s PICTUREs; one `refused (CSV_ROWS_INVALID)`
    problem per line that cannot be used. A directive shared by several
    cases (BEFORE-EACH, PROVIDER rows) is read once."""
    from lucille.mock.dsl.pictures import condition_names, field_pictures

    directives: dict[int, MockDirective] = {}
    for case in suite.test_cases:
        for directive in case.mocks:
            if directive.csv_rows:
                directives.setdefault(id(directive), directive)
    for directive in [*suite.before_all_mocks, *suite.before_each_mocks]:
        if directive.csv_rows:
            directives.setdefault(id(directive), directive)
    if not directives:
        return []
    pictures = field_pictures(program)
    conditions = condition_names(program)
    floats = float_fields(program)
    use_comma = (
        decimal_point_is_comma(program) if decimal_comma is None else decimal_comma
    )
    problems: list[str] = []
    for directive in directives.values():
        try:
            _directive_rows(
                directive,
                cut_dir,
                pictures,
                conditions,
                program,
                floats,
                decimal_comma=use_comma,
            )
        except CsvRowsError as exc:
            problems.append(f"refused ({CODE}): {exc}")
    return problems
