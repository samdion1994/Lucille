"""Codegen and harness side of `USE REAL FILE` / `EXPECT FILE` / `SAVE FILE`.

Integration tests level 2 (design/mock/2026-11-06-real-files-and-job-runs-design.md):
a real file's statements run as written (`engine.checks.expand_real_files`
answers each of its sites with a pass-through directive), so the program
really opens, reads and writes it. What this module adds:

* `rewrite_assigns`: each real file's SELECT ... ASSIGN names a file inside
  the run's sandbox (`FILES_DIR/<FILE>`), relative to the binary's working
  directory, which both toolchains set to the sandbox. Nothing outside the
  sandbox is ever opened.
* `insert_case_staging`: each case starts by deleting every real file and
  copying in the ones with a FROM source (`CBL_DELETE_FILE`,
  `CBL_COPY_FILE`, GnuCOBOL's own file routines), and ends by copying each
  checked file to `OUT_DIR/<case>-<n>`, so cases stay independent and
  each case's output survives the next case.
* `check_files`: after the run, every `EXPECT FILE` snapshot is compared
  with its golden file, record by record, and every `SAVE FILE` snapshot is
  written out.

An INDEXED real file is staged and saved as records, never as a file image
(GnuCOBOL's indexed files are its own format, one file per key with BDB, so
copying an image would lose its alternate keys): `insert_indexed_declarations`
adds a second SELECT on the same sandbox file with the program's own keys
(`IndexedFile`, from `indexed_layout`) plus a record-sequential staging file,
and `insert_case_staging` loads the FROM records through it with WRITE
before the case and unloads them with START / READ NEXT, in primary-key
order, for EXPECT / SAVE FILE after it. The FROM file and the snapshot are
fixed-length records of the FD's record length.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.cobol.api import is_fixed_comment_line
from lucille.core.paths import is_within_directory
from lucille.mock._lines import strip_inline_comment
from lucille.mock.model import FileCheck, MockTestSuite

logger = logging.getLogger(__name__)

#: Sandbox folders (relative to the binary's working directory).
FILES_DIR = "ut-files"
FIXTURES_DIR = "ut-fixtures"
OUT_DIR = "ut-out"
#: An empty file in the fixtures folder: the start of a non-OPTIONAL real
#: file with no FROM (`insert_case_staging`).
EMPTY_FIXTURE = f"{FIXTURES_DIR}/EMPTY"

#: Organizations a real file may have only when the program builds it
#: itself: no `FROM` data and no EXPECT / SAVE FILE (GnuCOBOL's indexed and
#: relative files are its own format, not VSAM images, so there is nothing
#: portable to stage or compare), as in `generate`'s round-trip case.
SELF_BUILT_ORGANIZATIONS = frozenset({"INDEXED", "RELATIVE"})

#: Organizations a real file may take FROM records and EXPECT / SAVE FILE
#: checks in, loaded and unloaded record by record (see the module doc).
KEYED_ORGANIZATIONS = frozenset({"INDEXED"})


@dataclass(frozen=True)
class IndexedKey:
    offset: int
    length: int
    duplicates: bool = False


@dataclass(frozen=True)
class IndexedFile:
    """An INDEXED file's record length and keys (the primary key first),
    as byte ranges of its record."""

    file: str
    record_length: int
    keys: tuple[IndexedKey, ...] = field(default_factory=tuple)


_ASSIGN_QUAL = r"(?:EXTERNAL|DYNAMIC|DISK|PRINTER|KEYBOARD|DISPLAY)"
_SELECT_CLAUSE_KW = (
    r"(?:TO|ASSIGN|ORGANIZATION|ACCESS|FILE|STATUS|RECORD|RELATIVE|ALTERNATE|"
    r"PADDING|RESERVE|SHARING|LOCK|PASSWORD|SEQUENTIAL|INDEXED|SELECT|"
    r"I-O-CONTROL|LINE\s+SEQUENTIAL)(?![A-Za-z0-9-])"
)
_ASSIGN_TARGET = rf"""(?:"(?:[^"]|"")*"|'(?:[^']|'')*'|(?!{_SELECT_CLAUSE_KW})[A-Za-z0-9][A-Za-z0-9-]*)"""
_ASSIGN_RE = re.compile(
    rf"\bASSIGN(\s+TO)?\s+(?:{_ASSIGN_QUAL}\s+)?{_ASSIGN_TARGET}",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"\.\s*$")
#: `ASSIGN` / `ASSIGN TO` ending a line: the name is on a following one.
_ASSIGN_ALONE_RE = re.compile(r"\bASSIGN(\s+TO)?\s*$", re.IGNORECASE)
#: The first token of a code line: the ASSIGN name continued from above.
_ASSIGN_NAME_RE = re.compile(
    rf"\s*((?:{_ASSIGN_QUAL}\s+)?{_ASSIGN_TARGET})", re.IGNORECASE
)


_FIXED_ID_TAG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_CASE_END_RE = re.compile(
    r'^           DISPLAY "__LUCILLE__(?:\[[A-Za-z0-9_-]+\])? CASE (?P<case_id>\S+) END"\.$'
)


def _is_case_end_marker(line: str, case_id: str) -> bool:
    match = _CASE_END_RE.match(line)
    return match is not None and match.group("case_id") == case_id


def _has_fixed_seq_area(text: str) -> bool:
    """True when *text* starts with a 6-digit fixed-format sequence number
    followed by a blank column-7 indicator."""
    return len(text) >= 7 and text[:6].isdigit() and text[6] == " "


def _has_fixed_id_area(text: str, code: str) -> bool:
    """True when *code* is a raw fixed-format card carrying an
    identification-area tag in columns 73-80 (e.g. NIST ``SQ1024.2``)."""
    if not (73 <= len(code) <= 80):
        return False
    seq_digits = _has_fixed_seq_area(text)
    if not seq_digits and (len(code) != 80 or text[:6].strip() or text[6] != " "):
        return False
    if code[70:72] != "  ":
        return False
    tag = code[72:].strip()
    if not tag or tag.endswith("."):
        return False
    if _FIXED_ID_TAG_RE.match(tag) is None:
        return False
    if not seq_digits and _ASSIGN_ALONE_RE.search(code[:72]) is not None:
        trailing_spaces = len(code[:72]) - len(code[:72].rstrip(" "))
        if trailing_spaces < 4 and "." not in tag:
            return False
    return True


def _code_area(text: str) -> str:
    """Return the COBOL code portion of *text* without comments.

    Normalized free-form lines (the standard input from `run_static_checks`)
    are never truncated at column 72. A raw fixed-format 80-column card (with
    either blank or 6-digit sequence numbers in columns 1-6) whose columns
    73-80 carry an identification-area tag separated by blank padding (e.g.
    NIST ``SQ1024.2``) still has that tag trimmed, and a 6-digit sequence
    number in columns 1-6 is blanked while preserving column offsets.
    """
    if is_fixed_comment_line(text) and (not text[:6].strip() or text[:6].isdigit()):
        return ""
    code = strip_inline_comment(text)
    if _has_fixed_id_area(text, code):
        code = code[:72]
    if _has_fixed_seq_area(code):
        code = "      " + code[6:]
    return code


@dataclass(frozen=True)
class FileLayout:
    """What the harness needs of one real file to compare it."""

    organization: str
    record_length: int | None
    specs: tuple[Any, ...] = ()
    #: A sequential file with `RECORD VARYING` / `RECORD CONTAINS m TO n`
    #: (a VB dataset): GnuCOBOL keeps it with a 4-byte header per record,
    #: which `to_gnucobol_variable` / `from_gnucobol_variable` translate.
    variable: bool = False


def _rdw_records(data: bytes) -> list[bytes] | None:
    """*data* as z/OS RDW records (2-byte big-endian length counting the
    4-byte RDW, then two zero bytes), or None when it is not exactly that."""
    records: list[bytes] = []
    at = 0
    while at < len(data):
        if at + 4 > len(data) or data[at + 2 : at + 4] != b"\0\0":
            return None
        size = int.from_bytes(data[at : at + 2], "big")
        if size < 4 or at + size > len(data):
            return None
        records.append(data[at + 4 : at + size])
        at += size
    return records if records else None


def variable_records(data: bytes, max_length: int | None) -> list[bytes]:
    """The records of a variable-length (VB) file a user supplied: RDW
    records (a VB dataset downloaded with its RDWs, what SAVE FILE writes),
    else one record per line when the data has line ends and every line
    fits the longest record, else fixed records of the longest record
    length: a line longer than any record says the LF bytes are data (a
    binary field), not record ends."""
    if not data:
        return []
    rdw = _rdw_records(data)
    if rdw is not None:
        return rdw
    if b"\n" in data:
        lines = data.replace(b"\r\n", b"\n").split(b"\n")
        if lines and lines[-1] == b"":
            lines.pop()
        if not max_length or all(len(line) <= max_length for line in lines):
            return lines
    size = max_length or len(data)
    return [data[i : i + size] for i in range(0, len(data), size)]


def to_gnucobol_variable(data: bytes, max_length: int | None) -> bytes:
    """User VB data (see `variable_records`) in GnuCOBOL's own variable
    sequential format (COB_VARSEQ_FORMAT 0: 2-byte big-endian length of
    the data, two zero bytes, the data)."""
    out = bytearray()
    for record in variable_records(data, max_length):
        if max_length:
            record = record[:max_length]
        out += len(record).to_bytes(2, "big") + b"\0\0" + record
    return bytes(out)


def from_gnucobol_variable(data: bytes) -> bytes:
    """GnuCOBOL's variable sequential file as RDW records (each length
    counts its 4-byte RDW), the form a VB dataset is transferred in."""
    out = bytearray()
    at = 0
    while at + 4 <= len(data):
        size = int.from_bytes(data[at : at + 2], "big")
        record = data[at + 4 : at + 4 + size]
        out += (len(record) + 4).to_bytes(2, "big") + b"\0\0" + record
        at += 4 + size
    return bytes(out)


def diff_specs(index: Any, file: str, length: int | None) -> tuple[Any, ...]:
    """The field specs `compare_file` may name differences with: those of
    *file*'s record when the FD has one 01 record with one view at fixed
    offsets (no ``REDEFINES`` overlay, no ``OCCURS ... DEPENDING ON``) that
    fills *length*. Empty otherwise, so the difference is shown as bytes
    and never against a layout the record may not have."""
    from lucille.cobol.api import DataGeneratorOptions, build_record_views

    records = list(index.records_for_file(file)) if index is not None else []
    if len(records) != 1:
        return ()
    try:
        views = build_record_views(
            records[0], DataGeneratorOptions().for_record_image()
        )
    except Exception:  # noqa: BLE001 - layout edge case falls back to a byte diff
        logger.debug("cannot build views for %s", file, exc_info=True)
        return ()
    if len(views.views) != 1 or views.views[0].offset_ambiguous:
        return ()
    specs = tuple(placed.spec for placed in views.views[0].fields)
    total = sum(int(getattr(spec, "storage_size", 0) or 0) for spec in specs)
    if total <= 0 or (length is not None and total != length):
        return ()
    return specs


def sandbox_name(file: str) -> str:
    return f"{FILES_DIR}/{file.upper()}"


def snapshot_name(case_id: str, index: int) -> str:
    return f"{OUT_DIR}/{case_id}-{index}"


def rewrite_assigns(
    lines: list[str], select_lines: dict[str, int], files: set[str]
) -> tuple[list[str], list[str]]:
    """(lines with each real file's ASSIGN pointed into the sandbox,
    problems). `select_lines` maps a file name to its SELECT's 1-based line
    in `lines`; the ASSIGN is looked for from there to the end of the
    SELECT sentence."""
    out = list(lines)
    problems: list[str] = []
    for file in sorted(files):
        start = select_lines.get(file)
        if start is None:
            problems.append(f"USE REAL FILE {file}: the program has no SELECT {file}")
            continue
        index = start - 1
        done = False
        pending = False  # ASSIGN [TO] seen, its name is on a later line
        while index < len(out):
            text = out[index]
            code = _code_area(text)
            if pending:
                name = _ASSIGN_NAME_RE.match(code)
                if name is not None:
                    out[index] = (
                        text[: name.start(1)]
                        + f'"{sandbox_name(file)}"'
                        + text[name.end(1) :]
                    )
                    done = True
                    break
            elif _ASSIGN_ALONE_RE.search(code) is not None:
                # `ASSIGN TO` ending the line: `TO` is no file name.
                pending = True
            else:
                match = _ASSIGN_RE.search(code)
                if match is not None:
                    out[index] = (
                        text[: match.start()]
                        + f'ASSIGN TO "{sandbox_name(file)}"'
                        + text[match.end() :]
                    )
                    done = True
                    break
            if _SENTENCE_END_RE.search(code):
                break
            index += 1
        if not done:
            problems.append(
                f"USE REAL FILE {file}: its SELECT has no ASSIGN TO <name> "
                "this run can point at a sandbox file"
            )
    return out, problems


def _call(routine: str, *args: str) -> str:
    quoted = " ".join(f'"{arg}"' for arg in args)
    return f'           CALL "{routine}" USING {quoted}'


def insert_case_staging(
    instrumented: list[str],
    suite: MockTestSuite,
    fixtures: dict[tuple[int, str], str],
    indexed: dict[str, IndexedFile] | None = None,
    start_empty: frozenset[str] = frozenset(),
) -> list[str]:
    """The instrumented source with each case's file staging added.

    `fixtures` maps (1-based case index, file) to the sandbox fixture path
    the case's FROM source was copied to. The setup goes right after the
    driver's `MOVE "<id>" TO UT-CURRENT-CASE` (before it resets
    RETURN-CODE, which the file routines set); the snapshots right before
    the case's END marker. An *indexed* file (see `insert_indexed_declarations`,
    whose numbering this shares) is loaded and unloaded record by record.
    A file in *start_empty* with no FROM starts as an empty file
    (`EMPTY_FIXTURE`, which the harness writes); any other starts absent."""
    indexed = indexed or {}
    number = {file: n for n, file in enumerate(sorted(indexed), start=1)}
    out = list(instrumented)
    for index, case in enumerate(suite.test_cases, start=1):
        if not case.real_files:
            continue
        case_id = f"{index:03d}"
        setup: list[str] = []
        for real in case.real_files:
            setup.append(_call("CBL_DELETE_FILE", sandbox_name(real.file)))
            fixture = fixtures.get((index, real.file))
            if real.file in number:
                setup += _load_lines(number[real.file], fixture)
            elif fixture is not None:
                setup.append(_call("CBL_COPY_FILE", fixture, sandbox_name(real.file)))
            elif real.file.upper() in start_empty:
                # no FROM: a cataloged empty dataset (DISP=MOD on a new one
                # opens EXTEND fine), not a missing file (status 35)
                setup.append(
                    _call("CBL_COPY_FILE", EMPTY_FIXTURE, sandbox_name(real.file))
                )
        teardown: list[str] = []
        for n, check in enumerate(case.file_checks):
            if check.file in number:
                teardown += _unload_lines(number[check.file], snapshot_name(case_id, n))
            else:
                teardown.append(
                    _call(
                        "CBL_COPY_FILE",
                        sandbox_name(check.file),
                        snapshot_name(case_id, n),
                    )
                )
        header = f"       UT-TESTCASE-{case_id}."
        try:
            start = out.index(header)
        except ValueError:
            continue
        move = f'           MOVE "{case_id}" TO UT-CURRENT-CASE'
        position = next((i for i in range(start, len(out)) if out[i] == move), start)
        out[position + 1 : position + 1] = setup
        end = next(
            (
                i
                for i in range(position, len(out))
                if _is_case_end_marker(out[i], case_id)
            ),
            None,
        )
        if end is not None and teardown:
            out[end:end] = teardown
    return out


def _records(data: bytes, layout: FileLayout | None) -> list[bytes]:
    if layout is not None and layout.variable:
        return variable_records(data, layout.record_length)
    if layout is not None and "LINE" in layout.organization.upper():
        text = data.replace(b"\r\n", b"\n")
        records = text.split(b"\n")
        if records and records[-1] == b"":
            records.pop()
        # GnuCOBOL drops trailing blanks of a LINE SEQUENTIAL record.
        return [record.rstrip(b" ") for record in records]
    if layout is not None and layout.record_length:
        size = layout.record_length
        return [data[i : i + size] for i in range(0, len(data), size)]
    return [data] if data else []


def _show(record: bytes) -> str:
    text = record.decode("latin-1")
    shown = "".join(ch if 32 <= ord(ch) < 127 else "." for ch in text)
    return f'"{shown[:80]}"' + ("..." if len(shown) > 80 else "")


def compare_file(
    actual: bytes, expected: bytes, layout: FileLayout | None
) -> str | None:
    """None when equal, else what differs (first differing record)."""
    from lucille.mock.splicer.semantic_diff import format_record_diff

    got = _records(actual, layout)
    want = _records(expected, layout)
    line_seq = layout is not None and "LINE" in layout.organization.upper()
    specs = layout.specs if layout is not None else ()
    for number, (a, b) in enumerate(zip(got, want, strict=False), start=1):
        if a != b:
            semantic = format_record_diff(a, b, specs, line_sequential=line_seq)
            if semantic is not None:
                return f"record {number} differs: {semantic}"
            return f"record {number} differs: expected {_show(b)}, got {_show(a)}"
    if len(got) != len(want):
        return f"expected {len(want)} record(s), got {len(got)}"
    return None


@dataclass
class FileCheckOutcome:
    case_index: int
    check: FileCheck
    failure: str | None = None
    recorded: bool = False


def _check_one_file(
    check: FileCheck,
    data: bytes | None,
    cut_dir: Path,
    anchor: Path,
    layout: FileLayout | None,
    record: bool,
    outcome: FileCheckOutcome,
) -> None:
    candidate = cut_dir / check.path
    if not is_within_directory(candidate, anchor):
        outcome.failure = (
            f'{check.kind} FILE {check.file} "{check.path}": '
            f"path escapes test directory {anchor}"
        )
        return
    if data is None:
        outcome.failure = (
            f"{check.kind} FILE {check.file}: the case left no file "
            f"{check.file} (never opened for output, or not closed)"
        )
        return
    target = candidate.resolve()
    if layout is not None and layout.variable:
        data = from_gnucobol_variable(data)
    if check.kind == "SAVE":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return
    if not target.is_file():
        if record:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            outcome.recorded = True
        else:
            outcome.failure = (
                f'EXPECT FILE {check.file} MATCHES "{check.path}": no such '
                "golden file (run with --record-expectations to record it)"
            )
        return
    difference = compare_file(data, target.read_bytes(), layout)
    if difference is not None:
        outcome.failure = (
            f'EXPECT FILE {check.file} MATCHES "{check.path}": {difference}'
        )


def check_files(
    suite: MockTestSuite,
    snapshots: dict[str, bytes],
    cut_dir: Path,
    layouts: dict[str, FileLayout],
    record: bool,
    ran: set[int],
) -> list[FileCheckOutcome]:
    """Compare every EXPECT FILE of a case that ran (1-based indexes in
    `ran`) with its golden file, and write every SAVE FILE. Under `record`
    (`--record-expectations`) a missing golden file is written from what the
    case produced. Paths resolving outside *cut_dir* are rejected."""
    outcomes: list[FileCheckOutcome] = []
    anchor = cut_dir.resolve()
    for index, case in enumerate(suite.test_cases, start=1):
        if index not in ran:
            continue
        case_id = f"{index:03d}"
        for n, check in enumerate(case.file_checks):
            outcome = FileCheckOutcome(case_index=index, check=check)
            outcomes.append(outcome)
            _check_one_file(
                check,
                snapshots.get(snapshot_name(case_id, n)),
                cut_dir,
                anchor,
                layouts.get(check.file),
                record,
                outcome,
            )
    return outcomes


# -- INDEXED real files ---------------------------------------------------------


def key_range(index: Any, file: str, name: str) -> tuple[int, int] | None:
    """(offset, length) of data name *name* in one of *file*'s records, an
    elementary field or a group (its fields' span); None when no record of
    the file holds it at one fixed offset."""
    from lucille.cobol.api import DataGeneratorOptions, build_record_views

    wanted = name.upper()
    options = DataGeneratorOptions().for_record_image()
    for record in index.records_for_file(file):
        try:
            views = build_record_views(record, options)
        except Exception:  # noqa: BLE001 - an unmeasurable record holds no key
            logger.debug("cannot build record views", exc_info=True)
            continue
        for view in [views.base, *views.overlays]:
            if view.offset_ambiguous:
                continue
            spans = [
                (placed.offset, placed.offset + placed.spec.storage_size)
                for placed in view.fields
                if wanted in (part.upper() for part in placed.spec.path)
            ]
            if spans:
                start = min(a for a, _ in spans)
                return start, max(b for _, b in spans) - start
    return None


def indexed_layout(
    index: Any, file: str, facts: Any, record_length: int | None
) -> IndexedFile | str:
    """*file*'s `IndexedFile`, or why its keys cannot be placed."""
    if not record_length:
        return f"the record length of {file} cannot be measured"
    if not facts.record_key:
        return f"{file} has no RECORD KEY"
    keys: list[IndexedKey] = []
    named = [(facts.record_key, False)] + [
        (alt.get("key"), bool(alt.get("duplicates_allowed")))
        for alt in facts.alternate_keys
    ]
    for name, duplicates in named:
        if not name:
            return f"{file} has an ALTERNATE RECORD KEY with no name"
        placed = key_range(index, file, str(name))
        if placed is None:
            return f"key {name} of {file} is not at one fixed place in its record"
        offset, length = placed
        if length <= 0 or offset + length > record_length:
            return f"key {name} of {file} does not fit its record"
        keys.append(IndexedKey(offset, length, duplicates))
    return IndexedFile(file.upper(), record_length, tuple(keys))


def _stage_names(n: int) -> dict[str, str]:
    return {
        "ix": f"UT-IX{n}",
        "sq": f"UT-SQ{n}",
        "rec": f"UT-IX{n}-R0",
        "sqrec": f"UT-SQ{n}-R",
        "st": f"UT-IX{n}-ST",
        "sqst": f"UT-SQ{n}-ST",
        "path": f"UT-SQ{n}-PATH",
        "eof": f"UT-IX{n}-EOF",
    }


def _declarations(
    indexed: dict[str, IndexedFile],
) -> tuple[list[str], list[str], list[str]]:
    """(SELECT lines, FD lines, WORKING-STORAGE lines) for each indexed file's
    loader: a dynamic-access SELECT on the program's sandbox file with the
    program's keys, and a record-sequential staging file whose name is set
    at run time."""
    selects: list[str] = []
    fds: list[str] = []
    storage: list[str] = []
    for n, (file, spec) in enumerate(sorted(indexed.items()), start=1):
        names = _stage_names(n)
        selects += [
            f'           SELECT {names["ix"]} ASSIGN TO "{sandbox_name(file)}"',
            "               ORGANIZATION IS INDEXED ACCESS MODE IS DYNAMIC",
            f"               RECORD KEY IS UT-IX{n}-K0",
        ]
        for k, key in enumerate(spec.keys[1:], start=1):
            dup = " WITH DUPLICATES" if key.duplicates else ""
            selects.append(f"               ALTERNATE RECORD KEY IS UT-IX{n}-K{k}{dup}")
        selects += [
            f"               FILE STATUS IS {names['st']}.",
            f"           SELECT {names['sq']} ASSIGN USING {names['path']}",
            "               ORGANIZATION IS RECORD SEQUENTIAL",
            f"               FILE STATUS IS {names['sqst']}.",
        ]
        length = spec.record_length
        fds.append(f"       FD {names['ix']}.")
        for k, key in enumerate(spec.keys):
            fds.append(f"       01 UT-IX{n}-R{k}.")
            if key.offset:
                fds.append(f"          05 FILLER PIC X({key.offset}).")
            fds.append(f"          05 UT-IX{n}-K{k} PIC X({key.length}).")
            rest = length - key.offset - key.length
            if rest:
                fds.append(f"          05 FILLER PIC X({rest}).")
        fds += [
            f"       FD {names['sq']}.",
            f"       01 {names['sqrec']} PIC X({length}).",
        ]
        storage += [
            f"       01 {names['st']} PIC XX.",
            f"       01 {names['sqst']} PIC XX.",
            f"       01 {names['path']} PIC X(256).",
            f"       01 {names['eof']} PIC X.",
        ]
    return selects, fds, storage


_HEADER_RES = {
    "select": re.compile(r"^\s*FILE-CONTROL\.\s*$", re.IGNORECASE),
    "fd": re.compile(r"^\s*FILE\s+SECTION\.\s*$", re.IGNORECASE),
    "storage": re.compile(r"^\s*WORKING-STORAGE\s+SECTION\.\s*$", re.IGNORECASE),
}


def insert_indexed_declarations(
    instrumented: list[str], indexed: dict[str, IndexedFile]
) -> tuple[list[str], list[str]]:
    """(the instrumented source with each indexed real file's loader
    declarations added after the first FILE-CONTROL, FILE SECTION and
    WORKING-STORAGE SECTION headers, problems)."""
    if not indexed:
        return instrumented, []
    out = list(instrumented)
    selects, fds, storage = _declarations(indexed)
    problems: list[str] = []
    # Last header first, so the earlier positions stay valid.
    spots: list[tuple[int, list[str]]] = []
    for kind, lines in (("select", selects), ("fd", fds), ("storage", storage)):
        at = next(
            (
                i
                for i, text in enumerate(out)
                if _HEADER_RES[kind].match(_code_area(text))
            ),
            None,
        )
        if at is None:
            problems.append(
                "USE REAL FILE of an INDEXED file: the program has no "
                + {
                    "select": "FILE-CONTROL",
                    "fd": "FILE SECTION",
                    "storage": "WORKING-STORAGE SECTION",
                }[kind]
                + " header to add its loader to"
            )
            continue
        spots.append((at, lines))
    if problems:
        return instrumented, problems
    for at, lines in sorted(spots, reverse=True):
        out[at + 1 : at + 1] = lines
    return out, []


def _load_lines(n: int, fixture: str | None) -> list[str]:
    """Before a case: the indexed file emptied, then (with FROM records)
    each staged record written through the loader's SELECT."""
    names = _stage_names(n)
    lines = [
        f"           OPEN OUTPUT {names['ix']}",
    ]
    if fixture is not None:
        lines += [
            f'           MOVE "{fixture}" TO {names["path"]}',
            f"           OPEN INPUT {names['sq']}",
            f'           MOVE "N" TO {names["eof"]}',
            f'           IF {names["sqst"]} NOT = "00"',
            f'               MOVE "Y" TO {names["eof"]}',
            "           END-IF",
            f'           PERFORM UNTIL {names["eof"]} = "Y"',
            f"               READ {names['sq']}",
            f'                   AT END MOVE "Y" TO {names["eof"]}',
            f"                   NOT AT END WRITE {names['rec']} FROM {names['sqrec']}",
            "               END-READ",
            f'               IF {names["sqst"]} NOT = "00"',
            f'                   MOVE "Y" TO {names["eof"]}',
            "               END-IF",
            "           END-PERFORM",
            f"           CLOSE {names['sq']}",
        ]
    lines.append(f"           CLOSE {names['ix']}")
    return lines


def _unload_lines(n: int, snapshot: str) -> list[str]:
    """After a case: the indexed file's records, in primary-key order,
    written to *snapshot* (nothing when the file cannot be opened)."""
    names = _stage_names(n)
    return [
        f"           OPEN INPUT {names['ix']}",
        f'           IF {names["st"]} = "00" OR {names["st"]} = "02"',
        f'               MOVE "{snapshot}" TO {names["path"]}',
        f"               OPEN OUTPUT {names['sq']}",
        f'               MOVE "N" TO {names["eof"]}',
        f"               MOVE LOW-VALUES TO UT-IX{n}-K0",
        f"               START {names['ix']} KEY IS NOT LESS THAN UT-IX{n}-K0",
        f'                   INVALID KEY MOVE "Y" TO {names["eof"]}',
        "               END-START",
        f'               PERFORM UNTIL {names["eof"]} = "Y"',
        f"                   READ {names['ix']} NEXT",
        f'                       AT END MOVE "Y" TO {names["eof"]}',
        f"                       NOT AT END WRITE {names['sqrec']} FROM {names['rec']}",
        "                   END-READ",
        f'                   IF {names["st"]} NOT = "00" AND {names["st"]} NOT = "02"',
        f'                       MOVE "Y" TO {names["eof"]}',
        "                   END-IF",
        "               END-PERFORM",
        f"               CLOSE {names['sq']}",
        f"               CLOSE {names['ix']}",
        "           END-IF",
    ]
