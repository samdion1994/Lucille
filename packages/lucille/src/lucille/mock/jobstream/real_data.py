"""`lu mock app init --data DIR`: real data files for the outside datasets.

Each outside dataset with no file in the inputs folder yet, and a file of
its name in one of the `--data` folders, is copied into the inputs folder
(`generate = "file"`), so the run reads the real records instead of
generated ones. The name is the dataset's, compared without case
(`PROD.CUST.MASTER`, `PROD.CNTL(MEMBER)`).

When a reading COBOL program's 01 record layout is available,
:func:`convert_real_input` decodes EBCDIC files (including ``COMP-3`` packed
decimal, ``COMP``/``BINARY`` integers, and signed zoned decimal) through
:class:`lucille.cobol.api.RecordDecoder`, flags or masks PII fields via
:mod:`lucille.cobol.api`, and re-encodes them for GnuCOBOL. It fails honest
on decode errors, trailing bytes, or ambiguous ``REDEFINES`` layouts (requiring
an explicit ``view`` selector on the dataset's ``[[input]]`` entry, read again
by ``app init --force``). An ASCII text file of newline-ended records is kept
as it is (the run hands it to a fixed-length file record by record), and its
lines are decoded one by one when ``--mask-pii`` has fields to redact.

When no record layout is available (for example, a utility-only JCL step),
:func:`copy_real_input` falls back to byte-for-byte CP037 text conversion and
refuses files that contain non-character binary bytes (`holds_binary`).
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lucille.cobol import api as cobol_api
from lucille.core.source_io import detect_encoding, is_ebcdic_codec
from lucille.mock.jobstream.signs import (
    MAINFRAME,
    NATIVE,
    detect_mainframe_signs,
    to_mainframe,
)
from lucille.mock.jobstream.utilities import line_framed

logger = logging.getLogger(__name__)

#: `AppInput.generate` of an input copied from a `--data` folder.
FROM_FILE = "file"
_EBCDIC = "cp037"

#: What `copy_real_input` / `convert_real_input` did with a file.
COPIED = "copied"
CONVERTED = "converted"
CONVERTED_LAYOUT = "converted_layout"
REFUSED = "refused"
REFUSED_DECODE = "refused_decode"
REFUSED_VIEW = "refused_view"

_REFUSED_OUTCOMES = frozenset({REFUSED, REFUSED_DECODE, REFUSED_VIEW})
_EBCDIC_DIGITS = frozenset(range(0xF0, 0xFA))
_ASCII_DIGITS = frozenset(range(0x30, 0x3A))


@dataclass
class RealInputResult:
    """Outcome of copying or converting one real `--data` file."""

    outcome: str
    detail: str | None = None
    pii_fields: dict[str, str] = field(default_factory=dict)
    masked_fields: dict[str, str] = field(default_factory=dict)
    detected_mainframe_signs: bool = False
    records_written: int = 0
    #: The file was written as it was read, in GnuCOBOL's sign form or with
    #: no signed field: `normalize_signs` can rewrite it for `mainframe`.
    native_signs: bool = False
    line_sequential: bool = False

    @property
    def refused(self) -> bool:
        return self.outcome in _REFUSED_OUTCOMES


def is_ebcdic(data: bytes) -> bool:
    return bool(data) and is_ebcdic_codec(detect_encoding(data))


def holds_binary(data: bytes) -> bool:
    """Whether EBCDIC `data` holds a byte that is no character: a control
    code other than X'00' (LOW-VALUES padding is common in text records).
    Packed and binary fields are made of such bytes (`X'012C'`, a
    halfword count), and converting them as characters changes them."""
    return any(
        0 < ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F
        for char in set(data.decode(_EBCDIC))
    )


def as_ascii(data: bytes) -> tuple[bytes, bool]:
    """(`data` as the run reads it, whether it was converted from EBCDIC)."""
    if not is_ebcdic(data):
        return data, False
    return data.decode(_EBCDIC).encode("latin-1", errors="replace"), True


def find_data_file(folders: list[Path], dataset: str) -> Path | None:
    """The file named `dataset` (without case) in the first folder that
    has one."""
    wanted = dataset.upper()
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.name.upper() == wanted:
                return path
    return None


def copy_real_input(source: Path, inputs: Path, dataset: str) -> str:
    """Write `source` into the inputs folder as `dataset`: `COPIED` as it
    is, `CONVERTED` from EBCDIC, or `REFUSED` (nothing written) when it is
    EBCDIC with packed or binary fields (`holds_binary`)."""
    raw = source.read_bytes()
    if is_ebcdic(raw) and holds_binary(raw):
        return REFUSED
    data, converted = as_ascii(raw)
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / dataset).write_bytes(data)
    return CONVERTED if converted else COPIED


def _select_view(
    views: Any, view_name: str | None, dataset: str
) -> tuple[Any, str | None]:
    available = list(views.views)
    if len(available) == 1 and not view_name:
        return available[0], None
    if not view_name:
        names = ", ".join(v.name for v in available)
        return None, (
            f"{dataset}: record has multiple REDEFINES views ({names}); "
            f'set view = "<NAME>" on its [[input]] entry in app.toml and run '
            "app init --force with the same --data again"
        )
    wanted = view_name.upper()
    for candidate in available:
        if candidate.name.upper() == wanted:
            return candidate, None
    names = ", ".join(v.name for v in available)
    return None, (
        f"{dataset}: unknown REDEFINES view {view_name!r} (available: {names})"
    )


def _sample_text_and_zoned(raw: bytes, selected: Any) -> tuple[bytes, bytes]:
    length = int(selected.length)
    if length <= 0:
        return b"", b""
    text_chunks: list[bytes] = []
    zoned_chunks: list[bytes] = []
    limit = min(len(raw), length * 20)
    for start in range(0, limit - length + 1, length):
        rec = raw[start : start + length]
        for pf in selected.fields:
            if pf.spec.is_filler or pf.length <= 0:
                continue
            usage = str(getattr(pf.spec, "usage", "") or "DISPLAY").upper()
            if usage != "DISPLAY":
                continue
            chunk = rec[pf.offset : pf.offset + pf.length]
            cat = pf.spec.category
            if cat in (
                cobol_api.FieldCategory.ALPHANUMERIC,
                cobol_api.FieldCategory.ALPHABETIC,
            ):
                text_chunks.append(chunk)
            elif cat is cobol_api.FieldCategory.NUMERIC:
                zoned_chunks.append(chunk)
    return b"".join(text_chunks), b"".join(zoned_chunks)


def _is_ebcdic_for_layout(raw: bytes, selected: Any) -> bool:
    """Detect whether *raw* is EBCDIC by inspecting DISPLAY text/zoned bytes
    (ignoring packed/binary fields that confuse whole-file detectors)."""
    if not raw:
        return False
    text_bytes, zoned_bytes = _sample_text_and_zoned(raw, selected)
    if text_bytes:
        return is_ebcdic(text_bytes)
    if zoned_bytes:
        ebcdic_hits = sum(1 for b in zoned_bytes if b in _EBCDIC_DIGITS)
        ascii_hits = sum(1 for b in zoned_bytes if b in _ASCII_DIGITS)
        return ebcdic_hits > ascii_hits
    return is_ebcdic(raw)


def _decode_errors_summary(decoded: Any) -> str | None:
    issues: list[str] = []
    for rec in decoded.records:
        for err in rec.record_errors:
            issues.append(f"record {rec.index + 1}: {err}")
        for fld in rec.fields:
            if fld.error:
                issues.append(f"record {rec.index + 1} field {fld.name}: {fld.error}")
        if len(issues) >= 3:
            break
    if decoded.trailing:
        issues.append(f"{len(decoded.trailing)} trailing byte(s)")
    if not issues:
        return None
    return "; ".join(issues[:3])


def _protected_indices(
    placed_fields: Sequence[Any], spans: Sequence[tuple[int, int]]
) -> set[int]:
    """The fields that overlap one of *spans* (offset, length): the record
    key and the bytes a key link reads or is read by, which the mask leaves
    as they are so files still match each other."""
    return {
        idx
        for idx, pf in enumerate(placed_fields)
        for start, length in spans
        if pf.offset < start + length and start < pf.offset + pf.length
    }


def _partly_protected(
    placed_fields: Sequence[Any], spans: Sequence[tuple[int, int]]
) -> dict[int, list[int]]:
    """Text fields that hold key bytes and other bytes: field index -> the
    character positions inside the field that a span covers. Such a field
    (an overlay that groups a key with other data under one name) is masked
    like any other and gets only those characters back. A field of another
    kind (packed, binary, edited) cannot be split and stays whole."""
    found: dict[int, list[int]] = {}
    for idx, pf in enumerate(placed_fields):
        if pf.spec.category is not cobol_api.FieldCategory.ALPHANUMERIC:
            continue
        covered = sorted(
            {
                pos - pf.offset
                for start, length in spans
                for pos in range(
                    max(start, pf.offset), min(start + length, pf.offset + pf.length)
                )
            }
        )
        if covered and len(covered) < pf.length:
            found[idx] = covered
    return found


def _restore_key_characters(
    rows: list[list[str]],
    original: list[list[str]],
    specs: list[Any],
    partial: dict[int, list[int]],
) -> None:
    for row, before in zip(rows, original, strict=True):
        for idx, positions in partial.items():
            if idx >= len(row) or row[idx] == before[idx]:
                continue
            size = int(specs[idx].size)
            masked = list(str(row[idx]).ljust(size)[:size])
            kept = str(before[idx]).ljust(size)
            for pos in positions:
                if pos < size:
                    masked[pos] = kept[pos]
            row[idx] = "".join(masked)


def _reencode_records(
    specs: list[Any],
    rows: list[list[str]],
    *,
    signs: str,
    line_sequential: bool = False,
) -> bytes:
    opts = cobol_api.EncodingOptions(charset=cobol_api.Charset.ASCII)
    records = [cobol_api.encode_record(specs, row, opts) for row in rows]
    if signs == MAINFRAME:
        records = [to_mainframe(rec, specs, line_sequential=False) for rec in records]
    if line_sequential:
        return b"".join(rec + b"\n" for rec in records)
    return b"".join(records)


def _lines(raw: bytes) -> list[bytes]:
    """The records of newline-framed *raw*, without their line ends."""
    return [line.rstrip(b"\r") for line in raw[:-1].split(b"\n")]


def _lines_fit(raw: bytes, length: int) -> bool:
    """Whether *raw* is newline-ended lines whose record data, the CR of a
    CRLF ending left out, is no longer than *length*."""
    return raw.endswith(b"\n") and all(len(line) <= length for line in _lines(raw))


def _decode_for_view(
    raw: bytes, views: Any, selected: Any, dataset: str, pii_map: dict[str, str]
) -> tuple[Any | None, bool, RealInputResult | None]:
    ebcdic = _is_ebcdic_for_layout(raw, selected)
    charset = cobol_api.Charset.EBCDIC if ebcdic else cobol_api.Charset.ASCII
    in_opts = cobol_api.EncodingOptions(charset=charset)
    try:
        decoded = cobol_api.RecordDecoder(views).decode_bytes(
            raw, view=selected.name, opts=in_opts
        )
    except cobol_api.RecordDecodingError as exc:
        return (
            None,
            ebcdic,
            RealInputResult(
                REFUSED_DECODE, detail=f"{dataset}: {exc}", pii_fields=pii_map
            ),
        )
    decode_error = _decode_errors_summary(decoded)
    if decode_error is not None:
        return (
            None,
            ebcdic,
            RealInputResult(
                REFUSED_DECODE, detail=f"{dataset}: {decode_error}", pii_fields=pii_map
            ),
        )
    return decoded, ebcdic, None


def _write_converted_layout(
    inputs: Path,
    dataset: str,
    decoded: Any,
    placed: list[Any],
    *,
    ebcdic: bool,
    mask_pii: bool,
    signs: str,
    keep_spans: Sequence[tuple[int, int]],
    pii_map: dict[str, str],
    line_sequential: bool = False,
    categories: Any = None,
) -> RealInputResult:
    """*categories*: the PII fields by index as the import classified them,
    other REDEFINES views included; the mask covers the same fields the
    warning names."""
    specs = [pf.spec for pf in placed]
    rows = [[fld.value for fld in rec.fields] for rec in decoded.records]
    masked_map: dict[str, str] = {}
    if mask_pii:
        original = rows
        partial = _partly_protected(placed, keep_spans)
        skip = _protected_indices(placed, keep_spans) - set(partial)
        rows, masked_map = cobol_api.mask_rows(
            specs, rows, skip_indices=skip, categories=categories
        )
        _restore_key_characters(rows, original, specs, partial)
    encoded = _reencode_records(
        specs, rows, signs=signs, line_sequential=line_sequential
    )
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / dataset).write_bytes(encoded)
    return RealInputResult(
        CONVERTED_LAYOUT if ebcdic else COPIED,
        pii_fields=pii_map,
        masked_fields=masked_map,
        detected_mainframe_signs=ebcdic,
        records_written=len(rows),
        # Written in GnuCOBOL's form: rewritten if the module switches.
        native_signs=signs != MAINFRAME,
        line_sequential=line_sequential,
    )


def _copy_unchanged(
    raw: bytes,
    inputs: Path,
    dataset: str,
    specs: list[Any],
    *,
    records: int,
    line_sequential: bool,
    pii_map: dict[str, str],
) -> RealInputResult:
    mainframe_signs = detect_mainframe_signs(
        raw, specs, line_sequential=line_sequential
    )
    inputs.mkdir(parents=True, exist_ok=True)
    (inputs / dataset).write_bytes(raw)
    return RealInputResult(
        COPIED,
        pii_fields=pii_map,
        detected_mainframe_signs=mainframe_signs,
        records_written=records,
        native_signs=not mainframe_signs,
        line_sequential=line_sequential,
    )


def normalize_signs(
    path: Path, record: Any, line_sequential: bool | None, view: str | None = None
) -> bool:
    """Rewrite the signed DISPLAY fields of the file at *path* (written in
    GnuCOBOL's form) in the mainframe's form, through *record*'s layout:
    its one view, or the `REDEFINES` view named *view* that the file was
    brought in with. *line_sequential* None: not known (a file kept from
    an earlier init), told from the bytes by `line_framed`. Whether the
    file changed."""
    try:
        views = cobol_api.build_record_views(
            record, cobol_api.DataGeneratorOptions().for_record_image()
        )
    except cobol_api.CopybookLayoutError:
        return False
    selected, problem = _select_view(views, view, path.name)
    if problem is not None:
        return False
    specs = [placed.spec for placed in selected.fields]
    data = path.read_bytes()
    if line_sequential is None:
        line_sequential = line_framed(data, int(selected.length))
    rewritten = to_mainframe(data, specs, line_sequential=line_sequential)
    if rewritten == data:
        return False
    path.write_bytes(rewritten)
    return True


def convert_real_input(
    source: Path,
    inputs: Path,
    dataset: str,
    *,
    record: Any | None = None,
    view: str | None = None,
    mask_pii: bool = False,
    signs: str = NATIVE,
    auto_signs: bool = False,
    key_span: tuple[int, int] | None = None,
    keep_spans: Sequence[tuple[int, int]] = (),
) -> RealInputResult:
    """Copy or convert *source* into ``inputs / dataset`` using *record* when
    available. Fails honest on decode errors, trailing bytes, or ambiguous
    ``REDEFINES`` layouts. With `mask_pii`, the bytes of *key_span* and of
    *keep_spans* (what key links read) are left as they are, and a file
    with no layout to find its fields by is refused, never copied unmasked."""
    if record is None and mask_pii:
        return RealInputResult(
            REFUSED_DECODE,
            detail=(
                f"{dataset}: no reading program's record layout was found, so "
                "its PII fields cannot be told apart to mask; nothing written"
            ),
        )
    if record is None:
        outcome = copy_real_input(source, inputs, dataset)
        return RealInputResult(
            outcome=outcome,
            detected_mainframe_signs=(outcome == CONVERTED),
        )
    raw = source.read_bytes()
    opts = cobol_api.DataGeneratorOptions().for_record_image()
    try:
        views = cobol_api.build_record_views(record, opts)
    except cobol_api.CopybookLayoutError as exc:
        return RealInputResult(REFUSED_DECODE, detail=f"{dataset}: {exc}")
    selected, view_error = _select_view(views, view, dataset)
    if view_error is not None:
        return RealInputResult(REFUSED_VIEW, detail=view_error)
    placed = list(selected.fields)
    specs = [pf.spec for pf in placed]
    classified = cobol_api.classify_view_fields(selected, views)
    pii_map = {specs[idx].column: cat.value for idx, cat in classified.items()}
    decoded, ebcdic, failure = _decode_for_view(raw, views, selected, dataset, pii_map)
    line_sequential = False
    if failure is not None and not ebcdic and _lines_fit(raw, int(selected.length)):
        # A text file of newline-ended records: the run hands it to a
        # fixed-length file record by record, so it is kept as it is.
        lines = _lines(raw)
        if not mask_pii:
            return _copy_unchanged(
                # A CR before the newline is the line ending, not data.
                b"".join(line + b"\n" for line in lines) if b"\r\n" in raw else raw,
                inputs,
                dataset,
                specs,
                records=len(lines),
                line_sequential=True,
                pii_map=pii_map,
            )
        padded = b"".join(line.ljust(int(selected.length)) for line in lines)
        decoded, ebcdic, failure = _decode_for_view(
            padded, views, selected, dataset, pii_map
        )
        line_sequential = True
    if failure is not None:
        return failure
    assert decoded is not None
    if not ebcdic and not mask_pii:
        return _copy_unchanged(
            raw,
            inputs,
            dataset,
            specs,
            records=len(decoded.records),
            line_sequential=False,
            pii_map=pii_map,
        )
    effective_signs = MAINFRAME if (auto_signs and ebcdic) else signs
    return _write_converted_layout(
        inputs,
        dataset,
        decoded,
        placed,
        ebcdic=ebcdic,
        mask_pii=mask_pii,
        signs=effective_signs,
        keep_spans=[*([key_span] if key_span else []), *keep_spans],
        pii_map=pii_map,
        line_sequential=line_sequential,
        categories=classified,
    )


def _slice_fixed(data: bytes, lrecl: int) -> list[bytes]:
    if lrecl <= 0 or len(data) % lrecl != 0:
        return []
    return [data[i : i + lrecl] for i in range(0, len(data), lrecl)]


def _records_of(data: bytes, lrecl: int, line_sequential: bool | None) -> list[bytes]:
    """The records of an inputs file: whole lines, each with its newline,
    for a text file (as it was brought in, or by `line_framed` when that is
    not known), else *lrecl*-byte records. Empty when neither fits."""
    framed = line_framed(data, lrecl) if line_sequential is None else line_sequential
    if framed and data.endswith(b"\n"):
        return [line.removesuffix(b"\r") + b"\n" for line in data[:-1].split(b"\n")]
    return _slice_fixed(data, lrecl)


def _is_line_record(data: bytes, lrecl: int, line_sequential: bool | None) -> bool:
    framed = line_framed(data, lrecl) if line_sequential is None else line_sequential
    return bool(framed) and data.endswith(b"\n")


def _key_bytes(record: bytes, offset: int, length: int, lines: bool) -> bytes:
    """The key a link compares: *length* bytes of the record's body. A line
    record's body is the line without its line ending, padded with spaces
    as the reading program sees it; a fixed record is compared as it is."""
    if not lines:
        return record[offset : offset + length]
    return record.rstrip(b"\r\n")[offset : offset + length].ljust(length, b" ")


def _keep_matching(
    records_by_ds: dict[str, list[bytes]],
    links: Sequence[Any],
    pinned: dict[str, set[bytes]] | None = None,
    lines: frozenset[str] = frozenset(),
) -> bool:
    """Drop every record of a link's source whose key bytes no record of
    its target holds, except a *pinned* one. Whether a record went."""
    changed = False
    for link in links:
        src_ds, tgt_ds = link.source.dataset.upper(), link.target.dataset.upper()
        if src_ds not in records_by_ds or tgt_ds not in records_by_ds:
            continue
        s_off, s_len = link.source.offset, link.source.length
        t_off, t_len = link.target.offset, link.target.length
        held = {
            _key_bytes(r, t_off, t_len, tgt_ds in lines) for r in records_by_ds[tgt_ds]
        }
        keep = (pinned or {}).get(src_ds, set())
        kept = [
            r
            for r in records_by_ds[src_ds]
            if _key_bytes(r, s_off, s_len, src_ds in lines) in held or r in keep
        ]
        if len(kept) != len(records_by_ds[src_ds]):
            records_by_ds[src_ds] = kept
            changed = True
    return changed


def _pinned(
    records_by_ds: dict[str, list[bytes]],
    links: Sequence[Any],
    frozen: set[str],
    lines: frozenset[str] = frozenset(),
) -> dict[str, set[bytes]]:
    """Dataset -> the records a file this run does not cut (*frozen*)
    depends on: those its records look up, those these look up in turn, and
    so on down every chain of links."""
    pinned: dict[str, set[bytes]] = {name: set(records_by_ds[name]) for name in frozen}
    grew = True
    while grew:
        grew = False
        for link in links:
            src_ds, tgt_ds = link.source.dataset.upper(), link.target.dataset.upper()
            if (
                tgt_ds in frozen
                or tgt_ds not in records_by_ds
                or not pinned.get(src_ds)
            ):
                continue
            s_off, s_len = link.source.offset, link.source.length
            t_off, t_len = link.target.offset, link.target.length
            wanted = {
                _key_bytes(record, s_off, s_len, src_ds in lines)
                for record in pinned[src_ds]
            }
            have = pinned.setdefault(tgt_ds, set())
            more = {
                record
                for record in records_by_ds[tgt_ds]
                if _key_bytes(record, t_off, t_len, tgt_ds in lines) in wanted
                and record not in have
            }
            if more:
                have.update(more)
                grew = True
    return pinned


def _cut(records: list[bytes], limit: int, pinned: set[bytes]) -> list[bytes]:
    return records[:limit] + [r for r in records[limit:] if r in pinned]


def subset_linked_inputs(
    inputs: Path,
    links: Sequence[Any],
    lrecls: dict[str, int],
    limit: int,
    only: set[str] | None = None,
    framing: dict[str, bool] | None = None,
) -> dict[str, tuple[int, int]]:
    """Keep at most *limit* records of every file a link looks up (its
    target) and of every file no link touches, and of a file that looks
    others up only the records whose keys every one of its targets still
    holds: each link is checked until nothing more goes, so no record is
    left pointing at one that was cut.

    *only*: the datasets (upper case) to cut, the files this run brought
    in. Any other file of the folder (one the user wrote) is never changed,
    and the records it looks up, and those these look up in turn, are kept
    beyond *limit* and through the checks, so it is not left pointing at a
    cut record either. *framing*: dataset -> whether it was
    brought in as a text file of lines; such a file is cut by whole lines.
    The files that shrank are written as a set (`publish_together`).
    Returns ``{dataset: (before, after)}`` for datasets that shrank."""
    if limit <= 0 or not inputs.is_dir():
        return {}
    files = {path.name.upper(): path for path in inputs.iterdir() if path.is_file()}
    records_by_ds: dict[str, list[bytes]] = {}
    before: dict[str, int] = {}
    frozen: set[str] = set()
    line_files: dict[str, bool] = {}
    for dataset, lrecl in sorted(lrecls.items()):
        name = dataset.upper()
        if name not in files:
            continue
        data = files[name].read_bytes()
        known = (framing or {}).get(name)
        recs = _records_of(data, lrecl, known)
        if recs:
            line_files[name] = _is_line_record(data, lrecl, known)
            records_by_ds[name] = recs
            before[name] = len(recs)
            if only is not None and name not in only:
                frozen.add(name)
    if not set(records_by_ds) - frozen:
        return {}
    ends = [
        (link.source.dataset.upper(), link.target.dataset.upper())
        for link in links
        if link.target.dataset.upper() in records_by_ds
        and link.source.dataset.upper() in records_by_ds
    ]
    sources = {source for source, _ in ends}
    targets = {target for _, target in ends}
    lines = frozenset(filter(line_files.get, line_files))
    pinned = _pinned(records_by_ds, links, frozen, lines)
    for dataset in records_by_ds:
        if dataset not in frozen and (dataset in targets or dataset not in sources):
            records_by_ds[dataset] = _cut(
                records_by_ds[dataset], limit, pinned.get(dataset, set())
            )
    cuttable = [link for link in links if link.source.dataset.upper() not in frozen]
    while _keep_matching(records_by_ds, cuttable, pinned, lines):
        pass
    changed: dict[str, tuple[int, int]] = {}
    contents: dict[Path, bytes] = {}
    for dataset, recs in records_by_ds.items():
        if len(recs) != before[dataset]:
            contents[files[dataset]] = b"".join(recs)
            changed[dataset] = (before[dataset], len(recs))
    publish_together(contents)
    return changed


#: Suffix of the files `publish_together` stages beside their targets.
STAGED_SUFFIX = ".lucille-staged"
#: Suffix of the file a replaced target is set aside under until the set is in.
BACKUP_SUFFIX = ".lucille-backup"


def _beside(target: Path, suffix: str) -> Path:
    """A name beside *target* that only this call uses."""
    return target.with_name(f".{target.name}.{uuid.uuid4().hex}{suffix}")


def _set_aside(target: Path, backup: Path) -> None:
    """Keep *target*'s bytes under *backup*: a second name for the same
    file where the disk allows it, so the target is never missing, else a
    rename."""
    try:
        os.link(target, backup)
    except OSError:
        os.replace(target, backup)


def _put_back(moved: list[tuple[Path, Path | None]]) -> list[str]:
    """Undo the moves of `publish_together`, newest first, by renaming each
    backup over its target (a target that was new is removed). Never a
    fresh write: a rename leaves a file whole or untouched. Returns what
    could not be put back, naming the backup that still holds the old
    bytes."""
    failed: list[str] = []
    for target, backup in reversed(moved):
        try:
            if backup is None:
                target.unlink(missing_ok=True)
            else:
                os.replace(backup, target)
        except OSError as exc:
            kept = f"; its earlier contents are in {backup}" if backup else ""
            failed.append(f"{target} could not be put back ({exc}){kept}")
    return failed


def publish_together(contents: Mapping[Path, bytes]) -> None:
    """Write files that only make sense as a set (a subset, key-linked
    inputs): every one is staged beside its target first, so a full disk or
    a refused write changes nothing, then each is moved into place, the
    file it replaces set aside under a backup name. If a move fails, the
    ones already made are undone by renaming the backups back and the
    error is raised: the set is all new or all old, short of the process
    being killed between two moves. A target that could not be put back is
    named on the error with the backup that holds its bytes, and that
    backup is kept."""
    temps: list[Path] = []
    staged: list[tuple[Path, Path]] = []
    moved: list[tuple[Path, Path | None]] = []
    keep: set[Path] = set()
    try:
        for target, data in contents.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = _beside(target, STAGED_SUFFIX)
            # Listed before it is written: a write that fails part-way
            # still leaves a file to clean up.
            temps.append(temp)
            with open(temp, "xb") as handle:
                handle.write(data)
            staged.append((target, temp))
        for target, temp in staged:
            backup: Path | None = None
            if target.is_file():
                backup = _beside(target, BACKUP_SUFFIX)
                temps.append(backup)
                _set_aside(target, backup)
            moved.append((target, backup))
            os.replace(temp, target)
    except OSError as exc:
        failed = _put_back(moved)
        for line in failed:
            exc.add_note(line)
        keep = {backup for _, backup in moved if backup is not None and failed}
        raise
    finally:
        for temp in temps:
            if temp not in keep:
                temp.unlink(missing_ok=True)
