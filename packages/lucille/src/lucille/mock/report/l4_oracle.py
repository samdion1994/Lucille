"""Offline L4 mainframe artifact oracle (`lucille.mock.report`).

Compares local GnuCOBOL test/dataset outputs against z/OS JES spool logs and
output dataset dumps dropped into ``--mainframe-output <dir>`` (after running
``lu mock export`` on the mainframe), performing copybook-aware differential
comparison via :func:`~lucille.mock.splicer.real_files.compare_file` and
promoting matching cases to verification level **L4 (Mainframe-confirmed)**.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lucille.mock.report.results import parse_stdout
from lucille.mock.splicer.real_files import FileLayout, compare_file

_SPOOL_MARKER = "__LUCILLE__"


@dataclass(frozen=True)
class L4ComparisonResult:
    """Outcome of comparing local test results against offline z/OS artifacts."""

    confirmed_cases: frozenset[str] = frozenset()
    spool_files: tuple[str, ...] = ()
    dataset_diffs: tuple[dict[str, str], ...] = ()
    divergences: tuple[dict[str, Any], ...] = ()
    errors: tuple[str, ...] = ()
    compared_datasets: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirmedCases": sorted(self.confirmed_cases),
            "spoolFiles": list(self.spool_files),
            "comparedDatasets": self.compared_datasets,
            "datasetDiffs": list(self.dataset_diffs),
            "divergences": list(self.divergences),
            "errors": list(self.errors),
        }


def _scan_spool_files(
    mainframe_dir: Path,
) -> tuple[list[str], dict[str, tuple[bool, list[str]]]]:
    """Scan *mainframe_dir* for JES spool logs containing ``__LUCILLE__``
    markers. Returns ``(spool_names, {case_name: (passed, failure_reasons)})``."""
    spool_files: list[str] = []
    by_case: dict[str, tuple[bool, list[str]]] = {}
    for entry in sorted(mainframe_dir.rglob("*")):
        if not entry.is_file():
            continue
        raw = entry.read_bytes()
        if _SPOOL_MARKER.encode("ascii") not in raw:
            continue
        text = raw.decode("utf-8", errors="replace")
        parsed = parse_stdout(text)
        if not parsed.results:
            continue
        spool_files.append(str(entry.relative_to(mainframe_dir)))
        for res in parsed.results:
            by_case[res.case_name] = (res.passed, list(res.failure_reasons))
    return spool_files, by_case


def _compare_datasets(
    mainframe_dir: Path,
    local_outputs: Mapping[str, bytes],
    layouts: Mapping[str, FileLayout],
) -> tuple[int, list[dict[str, str]]]:
    compared = 0
    diffs: list[dict[str, str]] = []
    for name, local_bytes in sorted(local_outputs.items()):
        mf_path = mainframe_dir / name
        if not mf_path.is_file():
            continue
        compared += 1
        mf_bytes = mf_path.read_bytes()
        layout = layouts.get(name) or layouts.get(name.upper())
        diff = compare_file(local_bytes, mf_bytes, layout)
        if diff is not None:
            diffs.append({"dataset": name, "difference": diff})
    return compared, diffs


def compare_mainframe_artifacts(
    mainframe_dir: Path,
    cases: Sequence[Mapping[str, Any]],
    *,
    local_outputs: Mapping[str, bytes] | None = None,
    layouts: Mapping[str, FileLayout] | None = None,
) -> L4ComparisonResult:
    """Compare local *cases* (and optional *local_outputs*) against offline
    z/OS artifacts in *mainframe_dir*."""
    if not mainframe_dir.is_dir():
        return L4ComparisonResult(
            errors=(f"mainframe output directory {mainframe_dir} does not exist",)
        )
    spool_files, mf_cases = _scan_spool_files(mainframe_dir)
    compared_ds, dataset_diffs = _compare_datasets(
        mainframe_dir, local_outputs or {}, layouts or {}
    )
    confirmed: set[str] = set()
    divergences: list[dict[str, Any]] = []
    for case in cases:
        name = str(case.get("name") or "")
        local_status = str(case.get("status") or "")
        mf_entry = mf_cases.get(name)
        if mf_entry is None:
            continue
        mf_passed, mf_reasons = mf_entry
        if local_status == "passed" and mf_passed:
            if not dataset_diffs:
                confirmed.add(name)
        elif (local_status == "passed") != mf_passed:
            divergences.append(
                {
                    "case": name,
                    "localStatus": local_status,
                    "mainframeStatus": "passed" if mf_passed else "failed",
                    "mainframeFailures": mf_reasons,
                }
            )
    errors: list[str] = []
    if not spool_files and compared_ds == 0:
        errors.append(
            f"no __LUCILLE__ JES spool logs or matching datasets found in {mainframe_dir}"
        )
    return L4ComparisonResult(
        confirmed_cases=frozenset(confirmed),
        spool_files=tuple(spool_files),
        dataset_diffs=tuple(dataset_diffs),
        divergences=tuple(divergences),
        errors=tuple(errors),
        compared_datasets=compared_ds,
    )
