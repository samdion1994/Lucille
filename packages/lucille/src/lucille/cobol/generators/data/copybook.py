"""The CopybookDataGenerator entry point and FD record framing.

Copybook parsing itself (:func:`parse_copybook_records`, :func:`select_record`,
:func:`wrap_copybook_fragment`) lives in :mod:`lucille.cobol.layout.copybook`
and is re-exported here.
"""

from __future__ import annotations

import logging
import os
import random
from dataclasses import replace

from lucille.core.source_io import read_source

from ...layout.copybook import (
    parse_copybook_records,
    select_record,
    wrap_copybook_fragment,
)
from ...layout.errors import CopybookLayoutError
from ...layout.fields import (
    FieldCategory,
    FieldSpec,
    LiteralCell,
    VaryingLength,
    expand_condition_values,
    flatten_record,
    occurs_expansion_caveats,
    pictureless_field_caveats,
)
from ...layout.options import DataGeneratorOptions
from ...layout.values import ValueFactory
from ...models.data_items import CobolDataItem, ConditionNameItem
from .dataset import GeneratedDataset
from .encoding import record_length
from .views import RecordView, build_record_views

logger = logging.getLogger(__name__)

__all__ = [
    "CopybookDataGenerator",
    "fd_record_length",
    "parse_copybook_records",
    "first_generatable_record",
    "select_record",
    "wrap_copybook_fragment",
]


def fd_record_length(
    records: list[CobolDataItem],
    chosen: CobolDataItem,
    options: DataGeneratorOptions | None = None,
) -> int | None:
    """The fixed-length ``LRECL`` of *chosen*'s file, when it is longer than
    *chosen* itself.

    Every 01 under one FD describes the same record area, so in a RECFM=F
    file each record is the file's length, whichever 01 it happens to be --
    not the length of the 01 somebody picked with ``--record``.  That length
    is the largest 01 under the FD (what the compiler sizes the area to), or
    the FD's own fixed ``RECORD CONTAINS n`` when that is larger still.  A
    ``RECORD CONTAINS`` smaller than the largest 01 does not shrink the area,
    so every 01 of one FD gets the same answer.

    ``None`` when the layout's own length already is the answer: *chosen*
    belongs to no FD/SD (a bare copybook, a WORKING-STORAGE record), or it
    is the longest record of its file.  Module-level, like
    :func:`select_record`, because ``gen-data`` and ``decode`` must frame
    the same source the same way.
    """
    fd_name = chosen.get_metadata("fd_file_name")
    if not fd_name:
        return None
    own = build_record_views(chosen, options).framing_length
    lrecl = max(
        [
            own,
            *(
                build_record_views(item, options).framing_length
                for item in records
                if item is not chosen and item.get_metadata("fd_file_name") == fd_name
            ),
        ]
    )
    block = (chosen.get_metadata("fd_clauses") or {}).get("record") or {}
    declared = block.get("max")
    if declared is not None and block.get("min") is None and not block.get("varying"):
        lrecl = max(lrecl, int(declared))
    return lrecl if lrecl > own else None


def _generatable_hint(
    records: list[CobolDataItem], options: DataGeneratorOptions
) -> str:
    """``"; generatable records: A, B"`` (or ``""`` when there are none)."""
    # Judged as `--record` judges a named record: one that itself
    # REDEFINES another 01 is a valid pick (#254).
    names = [
        r.name
        for r in records
        if flatten_record(r, options, ignore_root_redefines=True)
    ]
    if not names:
        return ""
    shown = ", ".join(names[:10]) + (" ..." if len(names) > 10 else "")
    return f"; records with generatable fields: {shown} (pick one with --record)"


def first_generatable_record(
    records: list[CobolDataItem],
    options: DataGeneratorOptions,
    filename: str = "<copybook>",
) -> CobolDataItem:
    """The record gen-data and decode use when no ``--record`` is given: the
    first 01 with at least one generatable field.

    The first 01 outright, which this used to be, is often an all-FILLER
    header or a one-line REDEFINES; the command then failed with "no
    generatable fields" although later records qualified.

    Raises:
        CopybookLayoutError: when no record has a generatable field, naming
            the records it looked at.
    """
    # Judged by the column-shaped defaults, not by *options*: a record image
    # includes FILLER, so an all-FILLER header 01 qualified for
    # ``--format record`` while the CSV and decode (which judge without
    # FILLER) skipped it, and a round trip generated through one 01 and
    # decoded through another. Only a copybook where no record has a named
    # field falls back to *options* (``--include-filler`` on all-FILLER).
    for judge in (DataGeneratorOptions(), options):
        for candidate in records:
            if flatten_record(candidate, judge):
                return candidate
    names = ", ".join(r.name for r in records[:10])
    raise CopybookLayoutError(
        f"{filename}: no record has generatable fields (all FILLER, REDEFINES, "
        f"or empty); records: {names}"
    )


class CopybookDataGenerator:
    """Generates synthetic CSV test data from a COBOL copybook layout.

    Example::

        generator = CopybookDataGenerator(DataGeneratorOptions(rows=50, seed=1))
        dataset = generator.generate_from_source(copybook_text)
        dataset.write_csv("customers.csv")
    """

    def __init__(self, options: DataGeneratorOptions | None = None) -> None:
        self.options = options or DataGeneratorOptions()

    # -- entry points -------------------------------------------------------

    def generate_from_file(
        self,
        path: str | os.PathLike[str],
        *,
        record: str | None = None,
        copybook_paths: list[str] | None = None,
        view: str | None = None,
        source_encoding: str | None = None,
    ) -> GeneratedDataset:
        """Read a copybook from *path* and generate a dataset from it.

        The copybook is decoded as the parser reads source (cp1252, EBCDIC
        records detected; #367), or as *source_encoding* when given; a lossy
        decode is the first of the dataset's ``caveats``.
        """
        decode_warnings: list[str] = []
        source = read_source(
            os.fspath(path), encoding=source_encoding, warnings=decode_warnings
        )
        dataset = self.generate_from_source(
            source,
            filename=str(path),
            record=record,
            copybook_paths=copybook_paths,
            view=view,
        )
        dataset.caveats[:0] = decode_warnings
        return dataset

    def generate_from_source(
        self,
        source: str,
        *,
        filename: str = "<copybook>",
        record: str | None = None,
        copybook_paths: list[str] | None = None,
        view: str | None = None,
    ) -> GeneratedDataset:
        """Parse *source* and generate a dataset from one of its records.

        Args:
            source: Copybook text, or a full COBOL program.
            filename: Name used in error messages.
            record: Which level-01 record to use.  Defaults to the first.
            copybook_paths: Directories to expand ``COPY`` statements from
                (see :func:`parse_copybook_records`).  A ``COPY`` left
                unexpanded is named in the dataset's ``caveats``.
            view: A ``REDEFINES`` view of the record to generate through
                (see :meth:`generate_from_record`).

        Raises:
            CopybookLayoutError: if the copybook has no usable layout, or the
                requested *record* is not present.
        """
        warnings: list[str] = []
        records = parse_copybook_records(
            source, filename=filename, copybook_paths=copybook_paths, warnings=warnings
        )
        if record is None:
            chosen = first_generatable_record(records, self.options, filename)
        else:
            chosen = self._select_record(records, record, filename)
            # A named record is the layout asked for, even one that itself
            # REDEFINES another 01 (#254); only nested REDEFINES stay out.
            if not flatten_record(chosen, self.options, ignore_root_redefines=True):
                raise CopybookLayoutError(
                    f"{chosen.name}: record has no generatable fields (all "
                    "FILLER, REDEFINES, or empty)"
                    + _generatable_hint(records, self.options)
                )
        dataset = self.generate_from_record(chosen, view=view)
        dataset.lrecl = fd_record_length(records, chosen, self.options)
        dataset.caveats[:0] = warnings
        return dataset

    def generate_from_record(
        self, record: CobolDataItem, *, view: str | None = None
    ) -> GeneratedDataset:
        """Generate a dataset from an already-parsed record item.

        The caller chose *record*, so a record that itself carries
        ``REDEFINES`` generates its own fields (#254), as the decoder reads
        them; a ``REDEFINES`` nested inside it is still left out, unless
        *view* names it: then the rows are the record read through that
        overlay (``decode --view`` names views the same way: the redefining
        item's own name or its qualified path), the overlay's fields in
        place of the ones it redefines.

        Raises:
            CopybookLayoutError: when *view* names no ``REDEFINES`` of the
                record.
        """
        auto_note = None
        self._selector: tuple[str, list[str]] | None = None
        if view is None:
            view, auto_note = self._numeric_overlay(record)
        fields = self._fields_for(record, view)
        selector = self._chosen_selector()
        if selector is not None:
            name, values = selector
            fields = [
                replace(spec, condition_values=list(values))
                if spec.name.upper() == name and self.options.use_condition_values
                else spec
                for spec in fields
            ]
        if not fields:
            raise CopybookLayoutError(
                f"{record.name}: record has no generatable fields "
                "(all FILLER, REDEFINES, or empty)"
            )

        seed = self.options.seed
        if seed is None:
            seed = random.randrange(2**31)
        rng = random.Random(seed)
        factory = ValueFactory(rng, self.options)

        rows = [
            [factory.value_for(spec, row) for spec in fields]
            for row in range(self.options.rows)
        ]
        # After the rows, deliberately: a copybook that declares no varying
        # range draws nothing here, and so generates byte-identical output to
        # a version of this package that had never heard of one.
        caveats = (
            occurs_expansion_caveats(record, self.options)
            + pictureless_field_caveats(fields)
            + self._unique_caveats(record, fields, factory)
            + ([auto_note] if auto_note else [])
        )
        varying = self._varying_for(record, fields, caveats)
        lengths = self._draw_lengths(varying, fields, rng)
        if lengths is not None:
            self._write_length_field(fields, rows, lengths, varying, factory)
        return GeneratedDataset(
            record_name=record.name,
            fields=fields,
            rows=rows,
            seed=seed,
            varying=varying,
            declared_lengths=lengths,
            caveats=caveats,
            record_image_gap=self._record_image_gap(record, fields),
        )

    def _fields_for(self, record: CobolDataItem, view: str | None) -> list[FieldSpec]:
        if view is None:
            return flatten_record(record, self.options, ignore_root_redefines=True)
        views = build_record_views(record, self.options)
        chosen = views.get(view)
        if chosen is None:
            shown = ", ".join(v.name for v in views.overlays[:10]) or "none"
            raise CopybookLayoutError(
                f"{record.name}: no REDEFINES view {view!r}; its views: {shown}"
            )
        if chosen.is_base:
            return flatten_record(record, self.options, ignore_root_redefines=True)
        self._check_view_options(record, chosen)
        return [
            placed.spec
            for placed in chosen.fields
            if self.options.include_filler or not placed.spec.is_filler
        ]

    def _chosen_selector(self) -> tuple[str, list[str]] | None:
        """The record-type field restriction `_numeric_overlay` chose."""
        return self._selector

    def _numeric_overlay(self, record: CobolDataItem) -> tuple[str | None, str | None]:
        """A REDEFINES that reads numbers over text (`BODY PIC X(6)` and
        `BODY-A REDEFINES BODY` with a COMP-3 field): the rows are generated
        through it, so a program reading that view finds valid numeric data.
        Read as text the bytes are still legal; the other way round, letters
        under a packed or zoned field are a data exception (S0C7). The
        first such overlay is taken; none when the options cannot lay a view
        out, or when the record has no nested REDEFINES. Returns the view's
        name and the caveat saying so."""
        opts = self.options
        if (
            not opts.numeric_overlay
            or opts.max_occurs is not None
            or not opts.expand_occurs
            or opts.include_redefines
            or not _has_nested_redefines(record)
        ):
            return None, None
        try:
            views = build_record_views(record, opts)
        except CopybookLayoutError:
            return None, None
        usable = [
            o
            for o in views.overlays
            if not (o.widens or o.offset_ambiguous or o.hidden_counters)
            and _numbers_over_text(views.base, o)
        ]
        if not usable:
            return None, None
        overlay = usable[0]
        note = (
            f"{record.name}: generated through {overlay.name} (REDEFINES "
            f"{overlay.redefines}), so its numeric fields hold valid data"
        )
        rivals = [o for o in usable[1:] if o.redefines == overlay.redefines]
        if rivals:
            note += self._record_type_note(record, overlay, rivals)
        return overlay.name, note

    def _record_type_note(
        self, record: CobolDataItem, overlay: RecordView, rivals: list[RecordView]
    ) -> str:
        """Tie the record type to the view generated through: with another
        numeric REDEFINES of the same bytes (BODY-A and BODY-C), the level-88
        naming the chosen view (TYPE-AMT over AMT in BODY-A) is the only one
        the type field is generated with (:attr:`_selector`), so no record
        claims the other type over bytes that type cannot read."""
        tied = _tied_condition(record, overlay)
        others = ", ".join(r.name for r in rivals)
        if tied is None or any(_tied_condition(record, r) is None for r in rivals):
            return (
                f"; {others} (another REDEFINES of {overlay.redefines}) reads "
                "these bytes as invalid numbers: no record type field ties a "
                "record to its view"
            )
        field, condition, values = tied
        self._selector = (field, values)
        shown = ", ".join(repr(v) for v in values)
        return (
            f"; every record is {field} {shown} ({condition}), the type "
            f"{overlay.name} describes: records read through {others} are not "
            "generated"
        )

    def _check_view_options(self, record: CobolDataItem, chosen: RecordView) -> None:
        """A view is laid out as a record image: every OCCURS expanded and
        no other REDEFINES; refuse options it cannot honour, and an overlay
        over a ``DEPENDING ON`` counter (the rows would put random bytes
        where the table's length is read)."""
        opts = self.options
        ignored = [
            flag
            for flag, on in (
                ("max_occurs", opts.max_occurs is not None),
                ("expand_occurs=False", not opts.expand_occurs),
                ("include_redefines", opts.include_redefines),
            )
            if on
        ]
        if ignored:
            raise CopybookLayoutError(
                f"{record.name}: a REDEFINES view is generated with every OCCURS "
                f"expanded and no other REDEFINES; {', '.join(ignored)} cannot "
                "apply to it"
            )
        if chosen.hidden_counters:
            names = ", ".join(c.spec.name for c in chosen.hidden_counters)
            raise CopybookLayoutError(
                f"{record.name}: view {chosen.name} covers the DEPENDING ON "
                f"counter {names}, so generated records would hold no valid "
                "table length; generate the record as declared instead"
            )

    def _record_image_gap(
        self, record: CobolDataItem, fields: list[FieldSpec]
    ) -> tuple[int, int] | None:
        """``(covered, full)`` byte lengths when these options' layout is
        shorter than the record-image one; ``None`` when it is not."""
        full_options = self.options.for_record_image()
        if full_options == self.options:
            return None
        try:
            full = record_length(
                flatten_record(record, full_options, ignore_root_redefines=True)
            )
            have = record_length(fields)
        except Exception:  # noqa: BLE001 -- a diagnostic, never a failure
            logger.debug("cannot measure the record image gap", exc_info=True)
            return None
        return (have, full) if have < full else None

    def _unique_caveats(
        self, record: CobolDataItem, fields: list[FieldSpec], factory: ValueFactory
    ) -> list[str]:
        """What ``unique_fields`` could not deliver (#526): a name that
        matches no generated column, and a column that repeats because its
        PICTURE ran out of distinct values."""
        caveats: list[str] = []
        known = {spec.name.upper() for spec in fields} | {
            spec.column.upper() for spec in fields
        }
        for name in self.options.unique_fields:
            if name.upper() not in known:
                caveats.append(
                    f"unique field {name} matches no generated field of record "
                    f"{record.name}; ignored"
                )
        for column in factory.duplicate_columns:
            caveats.append(
                f"unique field {column} repeats a value: its PICTURE cannot "
                f"hold {self.options.rows} distinct values"
            )
        for column in factory.condition_repeats:
            caveats.append(
                f"unique field {column} repeats a value: its level 88 values "
                f"are fewer than {self.options.rows}, and a value outside "
                "them would fail the program's tests"
            )
        return caveats

    # -- variable record length ---------------------------------------------

    def _varying_for(
        self,
        record: CobolDataItem,
        fields: list[FieldSpec],
        caveats: list[str] | None = None,
    ) -> VaryingLength | None:
        """The record-length range in force, or ``None`` for a fixed record.

        An explicit :attr:`DataGeneratorOptions.record_varying` wins -- it is
        the only way to say so for a bare copybook, which has no FD to read.
        Otherwise the record's own ``FD ... RECORD VARYING FROM min TO max``
        clause is used, which is present whenever the source parsed was a
        whole program rather than a copybook fragment.

        A range clamped or ignored to fit the layout appends a sentence
        saying so to *caveats* (see :meth:`VaryingLength.build`).
        """
        size = record_length(fields)
        declared = self.options.record_varying
        if declared is not None:
            return VaryingLength.build(
                declared[0],
                declared[1],
                None,
                size,
                caveats=caveats,
                source="requested RECORD VARYING",
            )
        return VaryingLength.from_fd_clauses(
            record.get_metadata("fd_clauses"), record_size=size, caveats=caveats
        )

    def _draw_lengths(
        self,
        varying: VaryingLength | None,
        fields: list[FieldSpec],
        rng: random.Random,
    ) -> list[int] | None:
        """One record length per row, drawn uniformly across the range.

        Uniform rather than weighted: the FD states the range and nothing
        else, so every length in it is equally a real record.  Drawn here,
        from the same seeded RNG the values came from, so a seed reproduces
        the record *lengths* as exactly as it reproduces their contents --
        which it could not if the encoder drew them at write time.

        Nothing is drawn when the record also has an ``OCCURS ... DEPENDING
        ON`` table.  Both mechanisms can be declared at once, but only one
        can decide, and the table does: its count is real data saying how
        many occurrences this record holds, while the FD range only bounds
        the length.  A drawn length would cut the table-trimmed body at an
        unrelated offset, and ``declared_lengths`` would report a number
        nothing honoured.

        Nothing is drawn either for an FD range without ``DEPENDING ON``
        (:attr:`VaryingLength.per_record` false): there each record is as
        long as its own 01, and a drawn length would cut it mid-field.
        """
        if (
            varying is None
            or not varying.per_record
            or any(spec.odo_controls for spec in fields)
        ):
            return None
        return [
            rng.randint(varying.minimum, varying.maximum)
            for _ in range(self.options.rows)
        ]

    @staticmethod
    def _write_length_field(
        fields: list[FieldSpec],
        rows: list[list[str]],
        lengths: list[int],
        varying: VaryingLength | None,
        factory: ValueFactory,
    ) -> None:
        """Put each row's own length in the ``DEPENDING ON`` field, if it has one.

        Usually it has none: the length item of a ``RECORD VARYING`` clause is
        normally a WORKING-STORAGE counter the program sets before a WRITE and
        the runtime fills in after a READ -- it travels in the RDW, not in the
        record.  When a copybook *does* put it in the record, leaving the
        generated value there would contradict the record's own length.
        """
        if varying is None or not varying.depending_on:
            return
        wanted = varying.depending_on.upper()
        for index, spec in enumerate(fields):
            if spec.name.upper() != wanted:
                continue
            for row, length in zip(rows, lengths, strict=True):
                row[index] = factory.render(spec, str(length))

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _select_record(
        records: list[CobolDataItem],
        record: str | None,
        filename: str,
    ) -> CobolDataItem:
        """Kept as a method for callers that already had it; see
        :func:`select_record`, which is the implementation."""
        return select_record(records, record, filename)


_TEXT_CATEGORIES = frozenset({FieldCategory.ALPHANUMERIC, FieldCategory.ALPHABETIC})
_NUMBER_CATEGORIES = frozenset({FieldCategory.NUMERIC, FieldCategory.FLOAT})


def _has_nested_redefines(record: CobolDataItem) -> bool:
    """Whether an item below *record* carries REDEFINES."""
    stack = [c for c in record.children if isinstance(c, CobolDataItem)]
    while stack:
        item = stack.pop()
        if item.redefines:
            return True
        stack.extend(c for c in item.children if isinstance(c, CobolDataItem))
    return False


#: Name parts too common to tie a level-88 to a view (TYPE-AMT: AMT counts).
_GENERIC_PARTS = frozenset({"TYPE", "REC", "RECORD", "CODE", "IS", "KIND", "BODY"})


def _parts(name: str) -> set[str]:
    return {p for p in name.upper().split("-") if p and p not in _GENERIC_PARTS}


def _conditions(item: CobolDataItem) -> list[tuple[str, str, list[str]]]:
    """Every level-88 under *item*: (field, condition name, values)."""
    found: list[tuple[str, str, list[str]]] = []
    for child in item.children:
        if isinstance(child, ConditionNameItem):
            # THRU ranges expanded the way the field domain is (`1 THRU 3` is
            # stored as ["1", "THROUGH:3"], no value of its own)
            picture = item.picture_clause
            raw = expand_condition_values(
                [str(v) for v in getattr(child, "values", [])],
                kinds=getattr(child, "value_kinds", None),
                scale=(picture.decimal_digits or 0) if picture else 0,
            )
            # a hex literal's cell keeps its bytes (X'41' is not the
            # character A in EBCDIC); expanded values are already unquoted
            values = [
                v if isinstance(v, LiteralCell) else str(v).strip("'\" ") for v in raw
            ]
            found.append((item.name.upper(), child.name.upper(), values))
        elif isinstance(child, CobolDataItem):
            found += _conditions(child)
    return found


def _tied_condition(
    record: CobolDataItem, overlay: RecordView
) -> tuple[str, str, list[str]] | None:
    """The level-88 that names *overlay*: its name shares a part with the
    overlay's own name or one of its fields (TYPE-AMT and AMT), or its
    value is the overlay name's last part (BODY-A and 'A'). ``None`` when
    no condition, or more than one field's, does."""
    start, end = overlay.offset, overlay.overlay_end
    inside = {
        part
        for p in overlay.fields
        if start <= p.offset < end
        for part in _parts(p.spec.name)
    } | _parts(overlay.name.split(".")[-1])
    last = overlay.name.split(".")[-1].upper().rsplit("-", 1)[-1]
    hits = [
        (field, name, values)
        for field, name, values in _conditions(record)
        if _parts(name) & inside or (len(values) == 1 and values[0].upper() == last)
    ]
    if not hits or len({h[0] for h in hits}) != 1:
        return None
    field = hits[0][0]
    values = [v for h in hits for v in h[2]]
    return field, " / ".join(h[1] for h in hits), values


def _numbers_over_text(base: RecordView, overlay: RecordView) -> bool:
    """*overlay* puts a numeric field where *base* holds only text."""
    start, end = overlay.offset, overlay.overlay_end
    under = [p for p in base.fields if p.offset < end and p.end > start]
    over = [p for p in overlay.fields if start <= p.offset < end]
    return (
        bool(under)
        and all(p.spec.category in _TEXT_CATEGORIES for p in under)
        and any(p.spec.category in _NUMBER_CATEGORIES for p in over)
    )
