"""The map's guided flows, in the order its Flows menu lists them:

1. journeys through the CICS screens (``online.py``): sign on, pick a
   screen on a menu, use it, go back;
2. the job chains a scheduler in the checkout runs (CA-7, Control-M:
   ``schedules.py``), each job saying what it does and hands to the next;
3. the jobs that do the most, every step in order with its datasets;
4. jobs no schedule runs, joined by the datasets they hand on;
5. transactions no journey reaches.

The batch side is ``batch.py``. Flow ids are unique across all of them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lucille.workspace.floorplan.batch import (
    BatchModel,
    dataset_chain_flows,
    every_job_flow,
    job_flows,
    schedule_flows,
    unique,
)
from lucille.workspace.floorplan.online import Moves, online_all
from lucille.workspace.floorplan.scan_data import ScanData
from lucille.workspace.floorplan.schedules import find_schedules
from lucille.workspace.floorplan.screens import mapsets

#: Flows of each kind written, at most.
MAX_SCHEDULES = 8
MAX_JOBS = 5
MAX_DATASET_CHAINS = 2


def build_flows(
    scan: ScanData,
    root: Path,
    routes: list[dict[str, Any]],
    model: BatchModel,
    purposes: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Every guided flow of the map of *scan* (checkout at *root*), its
    jobs read into *model* (``batch.build_batch``); *purposes* are the
    members' header comments (``purpose.py``)."""
    return build_all_flows(scan, root, routes, model, purposes)[0]


def build_all_flows(
    scan: ScanData,
    root: Path,
    routes: list[dict[str, Any]],
    model: BatchModel,
    purposes: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Moves]:
    """:func:`build_flows` (the suggested flows the Flows menu lists), one
    flow for every screen and every job, played from the Screens and Jobs
    menus (the journey to the screen, the job step by step; each carries
    the member it is about as ``about``), and how each CICS program hands
    control on (``online.Moves``)."""
    chains = find_schedules(root)
    by_name = model.by_name()
    scheduled = set()
    for chain in chains:  # only chains with a flow: two jobs here or more
        here = [by_name[j].file.path for j in chain.jobs if j in by_name]
        if len(here) >= 2:
            scheduled.update(here)
    online, every, moves = online_all(scan, root, routes, mapsets(scan, root), purposes)
    journeys = [f for f in online if f["id"].startswith("online.")]
    others = [f for f in online if not f["id"].startswith("online.")]
    flows = (
        journeys
        + schedule_flows(model, chains)[:MAX_SCHEDULES]
        + job_flows(model, scheduled, MAX_JOBS)
        + dataset_chain_flows(model, scheduled, MAX_DATASET_CHAINS)
        + others
    )
    taken: set[str] = set()
    for flow in flows:
        flow["id"] = unique(flow["id"], taken)
    more = [{**f, "about": p} for p, f in sorted(every.items())]
    more += [{**f, "about": p} for p, f in every_job_flow(model)]
    for flow in more:
        flow["id"] = unique("all." + flow["id"], taken)
    return flows, more, moves
