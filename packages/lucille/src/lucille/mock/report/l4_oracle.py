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
from lucille.mock.runtime._ebcdic import DEFAULT_CODEPAGE
from lucille.mock.splicer.real_files import FileLayout, compare_file

_SPOOL_MARKER = "__LUCILLE__"
_ASCII_MARKER = _SPOOL_MARKER.encode("ascii")
_EBCDIC_MARKER = _SPOOL_MARKER.encode(DEFAULT_CODEPAGE)
# ASA carriage-control characters a FBA/VBA print dataset starts each
# record with: blank (single space), 0 (double), - (triple), + (overprint),
# 1 (new page).
_ASA_CONTROLS = frozenset(" 0-+1")
# Record lengths of the print datasets a spool is commonly downloaded as
# when the transfer kept no line ends (binary FTP of a RECFM=FB(A) file).
_PRINT_LRECLS = (133, 121, 81, 80)


@dataclass(frozen=True)
class L4ComparisonResult:
    """Outcome of comparing local test results against offline z/OS artifacts."""

    confirmed_cases: frozenset[str] = frozenset()
    spool_files: tuple[str, ...] = ()
    dataset_diffs: tuple[dict[str, str], ...] = ()
    divergences: tuple[dict[str, Any], ...] = ()
    errors: tuple[str, ...] = ()
    compared_datasets: int = 0
    #: Local outputs with no file of their name in the mainframe directory.
    missing_datasets: tuple[str, ...] = ()
    #: Whether local outputs were given at all. False: a confirmation rests
    #: on the spool's case results alone, and says so.
    datasets_requested: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "confirmedCases": sorted(self.confirmed_cases),
            "spoolFiles": list(self.spool_files),
            "comparedDatasets": self.compared_datasets,
            "datasetComparison": (
                "performed" if self.datasets_requested else "not performed"
            ),
            "missingDatasets": list(self.missing_datasets),
            "datasetDiffs": list(self.dataset_diffs),
            "divergences": list(self.divergences),
            "errors": list(self.errors),
        }


def _scan_spool_files(
    mainframe_dir: Path,
) -> tuple[list[str], dict[str, list[tuple[bool, list[str]]]]]:
    """Scan *mainframe_dir* for JES spool logs containing ``__LUCILLE__``
    markers. Returns ``(spool_names, {case_name: [(passed,
    failure_reasons), ...]})``: every occurrence of a name, since TESTCASE
    names need not be unique and a later pass must not hide an earlier
    failure."""
    spool_files: list[str] = []
    by_case: dict[str, list[tuple[bool, list[str]]]] = {}
    for entry in sorted(mainframe_dir.rglob("*")):
        if not entry.is_file():
            continue
        text = _spool_text(entry.read_bytes())
        if text is None:
            continue
        parsed = parse_stdout(text)
        if not parsed.results:
            continue
        spool_files.append(str(entry.relative_to(mainframe_dir)))
        for res in parsed.results:
            by_case.setdefault(res.case_name, []).append(
                (res.passed, list(res.failure_reasons))
            )
    return spool_files, by_case


def _spool_text(raw: bytes) -> str | None:
    """The spool's text when it holds ``__LUCILLE__`` markers, else None.

    A spool downloaded in binary is CP037 EBCDIC: decoded as such, and when
    it kept no line ends it is cut into its fixed-width print records. An
    ASA carriage-control column in front of the markers is dropped, so the
    lines read as the test program DISPLAYed them."""
    if _ASCII_MARKER in raw:
        text = raw.decode("utf-8", errors="replace")
    elif _EBCDIC_MARKER in raw:
        text = raw.decode(DEFAULT_CODEPAGE).replace("\x85", "\n")
    else:
        return None
    if "\n" not in text.strip("\n"):
        text = _split_records(text)
    return "\n".join(_strip_asa(line.rstrip("\r")) for line in text.split("\n")) + "\n"


def _split_records(text: str) -> str:
    """Line-end-less fixed-width records, one per line (trailing blanks
    of each record dropped). Prefers an LRECL where ``__LUCILLE__`` aligns
    to column 0 or 1 (after an ASA carriage-control byte)."""
    divisors = [
        lrecl for lrecl in _PRINT_LRECLS if len(text) > lrecl and len(text) % lrecl == 0
    ]
    if not divisors:
        return text
    positions: list[int] = []
    pos = text.find(_SPOOL_MARKER)
    while pos >= 0:
        positions.append(pos)
        pos = text.find(_SPOOL_MARKER, pos + len(_SPOOL_MARKER))
    chosen = divisors[0]
    if positions:
        for lrecl in divisors:
            if all(p % lrecl in (0, 1) for p in positions):
                chosen = lrecl
                break
    return "\n".join(text[i : i + chosen].rstrip() for i in range(0, len(text), chosen))


def _strip_asa(line: str) -> str:
    if line[:1] in _ASA_CONTROLS and line[1:].startswith(_SPOOL_MARKER):
        return line[1:]
    return line


def _compare_datasets(
    mainframe_dir: Path,
    local_outputs: Mapping[str, bytes],
    layouts: Mapping[str, FileLayout],
) -> tuple[int, list[dict[str, str]], list[str]]:
    compared = 0
    diffs: list[dict[str, str]] = []
    missing: list[str] = []
    for name, local_bytes in sorted(local_outputs.items()):
        mf_path = mainframe_dir / name
        if not mf_path.is_file():
            # Asked to be compared and nothing to compare it with: the
            # evidence is incomplete, not clean.
            missing.append(name)
            continue
        compared += 1
        mf_bytes = mf_path.read_bytes()
        layout = layouts.get(name) or layouts.get(name.upper())
        diff = compare_file(local_bytes, mf_bytes, layout)
        if diff is not None:
            diffs.append({"dataset": name, "difference": diff})
    return compared, diffs, missing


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
    compared_ds, dataset_diffs, missing = _compare_datasets(
        mainframe_dir, local_outputs or {}, layouts or {}
    )
    local_status: dict[str, list[str]] = {}
    for case in cases:
        local_status.setdefault(str(case.get("name") or ""), []).append(
            str(case.get("status") or "")
        )
    confirmed: set[str] = set()
    divergences: list[dict[str, Any]] = []
    for name, statuses in local_status.items():
        occurrences = mf_cases.get(name)
        if not occurrences:
            continue
        local_ok = all(status == "passed" for status in statuses)
        mf_ok = all(passed for passed, _ in occurrences)
        # A name is confirmed only when every case of that name passed on
        # both sides: results are matched by name, so one failing
        # occurrence leaves every case of the name unconfirmed.
        if local_ok and mf_ok:
            if not dataset_diffs and not missing:
                confirmed.add(name)
        elif local_ok != mf_ok:
            divergences.append(
                {
                    "case": name,
                    "localStatus": "passed" if local_ok else "failed",
                    "mainframeStatus": "passed" if mf_ok else "failed",
                    "mainframeFailures": [
                        reason for _, reasons in occurrences for reason in reasons
                    ],
                }
            )
    errors: list[str] = []
    if not spool_files and compared_ds == 0:
        errors.append(
            f"no __LUCILLE__ JES spool logs or matching datasets found in {mainframe_dir}"
        )
    errors.extend(
        f"output dataset {name} has no counterpart in {mainframe_dir}: "
        "nothing is confirmed until every dataset given can be compared"
        for name in missing
    )
    return L4ComparisonResult(
        confirmed_cases=frozenset(confirmed),
        spool_files=tuple(spool_files),
        dataset_diffs=tuple(dataset_diffs),
        divergences=tuple(divergences),
        errors=tuple(errors),
        compared_datasets=compared_ds,
        missing_datasets=tuple(missing),
        datasets_requested=bool(local_outputs),
    )
