"""SYNCHRONIZED slack bytes: where IBM Enterprise COBOL inserts them in a record.

A ``SYNCHRONIZED`` binary, floating-point, index or pointer item is aligned
on a natural boundary *m* relative to the start of its 01 record (see
:func:`lucille.cobol._storage.sync_boundary`).  The Language Reference
("Slack bytes within records") gives the algorithm: add up the bytes of
every elementary item before the aligned one, slack included; when that sum
is not a multiple of *m*, ``m - r`` slack bytes go in "immediately following
the elementary data item preceding the binary item.  They are defined as if
they were an item with a level number equal to that of the elementary item
that immediately precedes the SYNCHRONIZED binary item, and are included in
the size of the group that contains them."

So the slack belongs to the *preceding* elementary item's parent group (and
every group above it), which is why :class:`SyncSlackPlan` keys it by that
item.  ``SYNCHRONIZED`` on a level-01 group synchronizes every elementary
item in it.

Three cases are not modelled, because the slack's place there is not
settled by that rule: a misaligned item inside a REDEFINES slot (or right
after one), a misaligned item inside an OCCURS group, and an OCCURS group
whose occurrence length would need slack *between* occurrences.  The plan
then names the first such item in :attr:`SyncSlackPlan.unmodelled` and stops
inserting slack, so the layout surfaces can flag every offset from there on
rather than report a confident guess ("exact by construction, or absent").

Lives in the models package because
:meth:`~lucille.cobol.models.data_items.CobolDataItem.calculate_size` needs it;
``layout.offsets`` and ``layout.fields`` read the same plan, so group
lengths, offsets and record images agree.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import lcm
from typing import TYPE_CHECKING

from .._storage import sync_boundary

if TYPE_CHECKING:
    from .data_items import CobolDataItem


@dataclass
class SyncSlackPlan:
    """Slack bytes for one 01/77 record.

    Attributes:
        after: ``id(item)`` of an elementary item (or elementary table) to
            the slack bytes that follow it, all occurrences included.
        unmodelled: The first SYNCHRONIZED item whose alignment this plan
            could not work out, or ``None`` when every one is exact.  No
            slack is planned at or after it.
    """

    after: dict[int, int] = field(default_factory=dict)
    unmodelled: CobolDataItem | None = None

    def slack_after(self, item: CobolDataItem) -> int:
        """Slack bytes right after *item* (0 for a group, or none)."""
        return self.after.get(id(item), 0)


def item_sync_boundary(item: CobolDataItem, record_synchronized: bool) -> int:
    """The boundary elementary *item* aligns on, or 0. *record_synchronized*
    is whether its 01 record carries SYNCHRONIZED (which applies to every
    elementary item in it)."""
    if not (item.synchronized or record_synchronized):
        return 0
    picture = item.picture_clause
    return sync_boundary(item.usage, picture.total_digits if picture else None)


def plan_sync_slack(record: CobolDataItem) -> SyncSlackPlan:
    """Where slack bytes go in *record* (a 01/77 root)."""
    walk = _Walk(record_synchronized=record.level == 1 and record.synchronized)
    children = record._direct_data_children()
    if children:
        walk.siblings(children, in_slot=False, in_table=False)
    return walk.plan


@dataclass
class _Walk:
    record_synchronized: bool
    plan: SyncSlackPlan = field(default_factory=SyncSlackPlan)
    offset: int = 0
    previous: CobolDataItem | None = None
    previous_in_slot: bool = False
    previous_in_table: bool = False
    #: True after any OCCURS DEPENDING ON / UNBOUNDED table (elementary or group).
    after_odo: bool = False
    #: Boundaries of the aligned items seen, for the OCCURS-group check.
    boundaries: list[int] = field(default_factory=list)

    @property
    def stopped(self) -> bool:
        return self.plan.unmodelled is not None

    def siblings(
        self, children: list[CobolDataItem], *, in_slot: bool, in_table: bool
    ) -> None:
        slots: list[list[CobolDataItem]] = []
        for child in children:
            if child.redefines and slots:
                slots[-1].append(child)
            else:
                slots.append([child])
        for slot in slots:
            start = self.offset
            end = start
            for member in slot:
                if self.stopped:
                    return
                self.offset = start
                self.item(member, in_slot=in_slot or len(slot) > 1, in_table=in_table)
                end = max(end, self.offset)
            self.offset = end

    def item(self, item: CobolDataItem, *, in_slot: bool, in_table: bool) -> None:
        children = item._direct_data_children()
        if not children:
            self.elementary(item, in_slot=in_slot, in_table=in_table)
            return
        occurs = item.occurs_clause
        if occurs is None:
            self.siblings(children, in_slot=in_slot, in_table=in_table)
            return
        start = self.offset
        seen = len(self.boundaries)
        self.siblings(children, in_slot=in_slot, in_table=True)
        if self.stopped:
            return
        inner = self.boundaries[seen:]
        occurrence = self.offset - start
        if inner and occurrence % lcm(*inner):
            # Slack would fall between occurrences: not modelled.
            self.plan.unmodelled = _first_aligned(item, self.record_synchronized)
            return
        times = occurs.max_times or occurs.min_times or 1
        self.offset = start + occurrence * times
        if occurs.depending_on or occurs.is_unbounded:
            self.after_odo = True

    def elementary(self, item: CobolDataItem, *, in_slot: bool, in_table: bool) -> None:
        occurs = item.occurs_clause
        has_occurs = occurs is not None
        boundary = item_sync_boundary(item, self.record_synchronized)
        if boundary:
            self.boundaries.append(boundary)
            if self.after_odo:
                self.plan.unmodelled = item
                return
            remainder = self.offset % boundary
            if remainder:
                if not self._insert_slack(
                    item, boundary - remainder, in_slot, in_table
                ):
                    return
            if has_occurs and item._occurrence_size() % boundary:
                self.plan.unmodelled = item
                return
        self.offset += item.calculate_size()
        self.previous = item
        self.previous_in_slot = in_slot
        self.previous_in_table = in_table or has_occurs
        if occurs is not None and (occurs.depending_on or occurs.is_unbounded):
            self.after_odo = True

    def _insert_slack(
        self, item: CobolDataItem, slack: int, in_slot: bool, in_table: bool
    ) -> bool:
        previous = self.previous
        if (
            previous is None
            or in_slot
            or in_table
            or self.previous_in_slot
            or self.previous_in_table
        ):
            self.plan.unmodelled = item
            return False
        self.plan.after[id(previous)] = self.plan.after.get(id(previous), 0) + slack
        self.offset += slack
        return True


def _first_aligned(group: CobolDataItem, record_synchronized: bool) -> CobolDataItem:
    """The first aligned elementary item in *group* (source order)."""
    for child in group._direct_data_children():
        if child._direct_data_children():
            found = _first_aligned(child, record_synchronized)
            if found is not child:
                return found
        elif item_sync_boundary(child, record_synchronized):
            return child
    return group
